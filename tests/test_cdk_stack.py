"""Offline checks of the template cdk/stack.py synthesizes. No AWS account, no network, no Docker.

Pattern reused from Week 9 (week9-search-recs/tests/test_cdk_stack.py): a
problems() judge lists everything wrong with a template, the real template
must have no problems, and SABOTAGED copies must each be noticed, so a silent
weakening of the checks would also fail.

WHAT IT CANNOT SHOW: that AWS accepts the template, that the images build, or
that the model loads. Only a real deploy plus scripts/preflight.py shows that.
"""
import copy
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "cdk"))

cdk = pytest.importorskip("aws_cdk")
from aws_cdk import assertions  # noqa: E402

from stack import LlmServingStack  # noqa: E402

BASE_CONTEXT = {"model_bucket": "info7375-models-test", "model_key": "models/Qwen3.5-2B-Q4_K_M.gguf"}
OUTPUTS = {"PublicAlbDns", "ClusterName", "GatewayServiceName", "InferenceServiceName", "DashboardUrl"}


def synth(**context):
    ctx = dict(BASE_CONTEXT)
    ctx.update({k: str(v) for k, v in context.items()})
    app = cdk.App(context=ctx)
    stack = LlmServingStack(app, "LlmServingStack", env=cdk.Environment(region="us-east-1"))
    return assertions.Template.from_stack(stack).to_json()


def of_type(t, typ):
    return {k: v for k, v in t["Resources"].items() if v["Type"] == typ}


def containers(t):
    out = {}
    for td in of_type(t, "AWS::ECS::TaskDefinition").values():
        for c in td["Properties"]["ContainerDefinitions"]:
            out[c["Name"]] = (c, td["Properties"])
    return out


def env(container):
    return {e["Name"]: e["Value"] for e in container.get("Environment", [])}


def problems(t):
    """Everything wrong with the template, as sentences. Empty list = as designed."""
    found = []
    res = t.get("Resources", {})
    albs = of_type(t, "AWS::ElasticLoadBalancingV2::LoadBalancer")
    schemes = sorted(a["Properties"].get("Scheme", "internet-facing") for a in albs.values())
    if schemes != ["internal", "internet-facing"]:
        found.append("need exactly one public and one internal ALB, got {}".format(schemes))
    listeners = {(l["Properties"]["Port"], l["Properties"]["Protocol"]) for l in of_type(t, "AWS::ElasticLoadBalancingV2::Listener").values()}
    if listeners != {(80, "HTTP"), (8080, "HTTP")}:
        found.append("listeners must be public :80 HTTP and internal :8080 explicit HTTP, got {}".format(listeners))
    tgs = of_type(t, "AWS::ElasticLoadBalancingV2::TargetGroup")
    tg_ports = sorted((g["Properties"]["Port"], g["Properties"].get("HealthCheckPath")) for g in tgs.values())
    if tg_ports != [(8000, "/health"), (8080, "/health")]:
        found.append("target groups must be gateway :8000 and inference :8080 with /health checks, got {}".format(tg_ports))

    cs = containers(t)
    for name in ("Gateway", "Inference", "ModelFetcher"):
        if name not in cs:
            found.append("container {} missing".format(name))
    if found:
        return found
    inf, inf_td = cs["Inference"]
    gw, gw_td = cs["Gateway"]
    fetch, _ = cs["ModelFetcher"]
    for c, td in (cs["Inference"], cs["Gateway"]):
        rp = td.get("RuntimePlatform", {})
        if rp.get("CpuArchitecture") != "X86_64" or rp.get("OperatingSystemFamily") != "LINUX":
            found.append("{} is not Linux x86_64".format(c["Name"]))
        if "ResourceRequirements" in c or any("gpu" in json.dumps(td).lower() for _ in [0]):
            found.append("{} requests a GPU: never on the course Fargate task".format(c["Name"]))
    if fetch.get("Essential") is not False:
        found.append("ModelFetcher must be non-essential (an init container)")
    deps = inf.get("DependsOn", [])
    if {"ContainerName": "ModelFetcher", "Condition": "SUCCESS"} not in deps:
        found.append("Inference must wait for ModelFetcher SUCCESS, got {}".format(deps))
    mounts = {c["Name"]: c.get("MountPoints", []) for c in (inf, fetch)}
    if mounts["Inference"] != [{"ContainerPath": "/models", "ReadOnly": True, "SourceVolume": "models"}]:
        found.append("Inference must mount /models read-only: {}".format(mounts["Inference"]))
    if mounts["ModelFetcher"] != [{"ContainerPath": "/models", "ReadOnly": False, "SourceVolume": "models"}]:
        found.append("ModelFetcher must mount /models read-write: {}".format(mounts["ModelFetcher"]))

    e_inf, e_gw = env(inf), env(gw)
    if e_gw.get("GATEWAY_SLOTS") != e_inf.get("LLAMA_PARALLEL"):
        found.append("gateway slots {} != llama-server --parallel {}".format(e_gw.get("GATEWAY_SLOTS"), e_inf.get("LLAMA_PARALLEL")))
    if e_gw.get("INFERENCE_CTX") != e_inf.get("LLAMA_CTX"):
        found.append("gateway ctx {} != llama-server --ctx-size {}".format(e_gw.get("INFERENCE_CTX"), e_inf.get("LLAMA_CTX")))
    if "EXPOSE_DEBUG" in e_gw or e_gw.get("DIAGNOSTIC_MODE") not in ("public", "instructor"):
        found.append("gateway diagnostic mode must be explicit (no legacy EXPOSE_DEBUG)")
    for key in ("MAX_OUTPUT_TOKENS", "QUOTA_POLICY", "SAFETY_MODE", "INFERENCE_READ_TIMEOUT_S"):
        if key not in e_gw:
            found.append("gateway env {} missing".format(key))
    if "BLUEFALCON42" in json.dumps(t):
        found.append("the canary string must not be baked into the template")

    services = of_type(t, "AWS::ECS::Service")
    for s in services.values():
        if s["Properties"].get("HealthCheckGracePeriodSeconds") is None:
            found.append("an ECS service lost its health check grace period")
    for svc in services.values():
        breaker = svc["Properties"].get("DeploymentConfiguration", {}).get("DeploymentCircuitBreaker", {})
        if not (breaker.get("Enable") and breaker.get("Rollback")):
            found.append("an ECS service lost its deployment circuit breaker with rollback")
    gw_services = [s for s in services.values() if s["Properties"]["LoadBalancers"][0]["ContainerName"] == "Gateway"]
    gw_count = gw_services[0]["Properties"].get("DesiredCount") if gw_services else None
    caches = of_type(t, "AWS::ElastiCache::CacheCluster")
    if gw_count is None or (gw_count != 1 and not ("REDIS_URL" in e_gw and caches)):
        found.append("more than one gateway task needs shared seats (REDIS_URL and a Redis node); otherwise exactly one gateway")
    for c in caches.values():
        if c["Properties"].get("Engine") != "redis" or c["Properties"].get("NumCacheNodes") != 1:
            found.append("the seat store must be one Redis node")

    # Security groups: inference only reachable from its ALB; internal ALB only from the gateway.
    ingress = [r for r in res.values() if r["Type"] == "AWS::EC2::SecurityGroupIngress"]
    for sg in of_type(t, "AWS::EC2::SecurityGroup").values():
        for rule in sg["Properties"].get("SecurityGroupIngress", []):
            if rule.get("CidrIp") == "0.0.0.0/0" and rule.get("FromPort") != 80:
                found.append("a security group is open to the internet on port {}".format(rule.get("FromPort")))
    for rule in [r for r in ingress if r["Properties"].get("FromPort") == 6379]:
        if "CidrIp" in rule["Properties"] or "SourceSecurityGroupId" not in rule["Properties"]:
            found.append("Redis (6379) must be reachable only from the gateway security group")
    ports_8080 = [r for r in ingress if r["Properties"].get("FromPort") == 8080]
    if not ports_8080 or any("CidrIp" in r["Properties"] for r in ports_8080):
        found.append("port 8080 ingress must come from security groups, never a CIDR")

    # IAM: the inference task role may only READ the model bucket.
    for pol in of_type(t, "AWS::IAM::Policy").values():
        for st in pol["Properties"]["PolicyDocument"]["Statement"]:
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            if any(a.startswith("s3:") and not (a.startswith("s3:Get") or a.startswith("s3:List")) for a in actions):
                found.append("an IAM policy grants S3 write/delete: {}".format(actions))

    dash = json.dumps(of_type(t, "AWS::CloudWatch::Dashboard"))
    for metric in ("SlotsBusy", "RequestsQueued", "TTFTms", "RejectedCapacity", "RejectedRateLimit",
                   "GatewayReservations", "Completed", "Aborted", "HTTPCode_ELB_504_Count"):
        if metric not in dash:
            found.append("dashboard is missing {}".format(metric))
    if not OUTPUTS <= set(t.get("Outputs", {})):
        found.append("outputs missing: {}".format(sorted(OUTPUTS - set(t.get("Outputs", {})))))
    return found


@pytest.fixture(scope="module")
def default_template():
    return synth()


def test_default_template_has_no_problems(default_template):
    assert problems(default_template) == []


def test_class_sizing_defaults(default_template):
    cs = containers(default_template)
    inf, inf_td = cs["Inference"]
    gw, gw_td = cs["Gateway"]
    assert (inf_td["Cpu"], inf_td["Memory"]) == ("4096", "8192")
    assert (gw_td["Cpu"], gw_td["Memory"]) == ("512", "1024")
    e = env(inf)
    assert (e["LLAMA_PARALLEL"], e["LLAMA_CTX"], e["LLAMA_THREADS"]) == ("4", "8192", "4")
    g = env(gw)
    assert g["MAX_OUTPUT_TOKENS"] == "512" and g["QUOTA_POLICY"] == "standard" and g["DIAGNOSTIC_MODE"] == "public"
    assert g["SAFETY_CANARY"] == "false"


def test_one_slot_context_changes_both_settings_together():
    t = synth(inference_slots=1)
    cs = containers(t)
    assert env(cs["Inference"][0])["LLAMA_PARALLEL"] == "1"
    assert env(cs["Gateway"][0])["GATEWAY_SLOTS"] == "1"
    assert problems(t) == []


def test_scenario_b_context_flows_to_gateway():
    t = synth(inference_ctx=16384, alb_idle_timeout_s=180)
    g = env(containers(t)["Gateway"][0])
    assert g["INFERENCE_CTX"] == "16384"   # gateway computes 16384 / 4 = 4096 per slot
    idle = [a["Properties"]["LoadBalancerAttributes"] for a in of_type(t, "AWS::ElasticLoadBalancingV2::LoadBalancer").values()]
    assert all({"Key": "idle_timeout.timeout_seconds", "Value": "180"} in attrs for attrs in idle)


@pytest.mark.parametrize("ctx", [
    {"gateway_count": 2, "redis": "false"},   # two gateways would each count their own seats
    {"gateway_count": 5},
    {"quota_policy": "unlimited"},
    {"diagnostic_mode": "debug"},
    {"safety_mode": "regex"},
    {"inference_slots": "four"},
    {"max_output_tokens": 2048},           # 8192 / 4 = 2048 per slot: no room for a prompt
    {"inference_slots": 32, "inference_ctx": 8192},
])
def test_bad_context_is_refused_at_synth(ctx):
    with pytest.raises(ValueError):
        synth(**ctx)


def sabotage(template, mutate):
    broken = copy.deepcopy(template)
    mutate(broken)
    return problems(broken)


def _container(t, name):
    for td in of_type(t, "AWS::ECS::TaskDefinition").values():
        for c in td["Properties"]["ContainerDefinitions"]:
            if c["Name"] == name:
                return c


def _set_env(t, name, key, value):
    for e in _container(t, name)["Environment"]:
        if e["Name"] == key:
            e["Value"] = value


@pytest.mark.parametrize("label,mutate,expect", [
    ("gateway slots drift from --parallel", lambda t: _set_env(t, "Gateway", "GATEWAY_SLOTS", "8"), "gateway slots"),
    ("inference mount made writable", lambda t: _container(t, "Inference")["MountPoints"][0].update(ReadOnly=False), "read-only"),
    ("startup dependency removed", lambda t: _container(t, "Inference").pop("DependsOn"), "ModelFetcher SUCCESS"),
    ("GPU requested", lambda t: _container(t, "Inference").update(ResourceRequirements=[{"Type": "GPU", "Value": "1"}]), "GPU"),
    ("internal listener lost explicit HTTP", lambda t: [l["Properties"].update(Protocol="HTTPS") for l in of_type(t, "AWS::ElasticLoadBalancingV2::Listener").values() if l["Properties"]["Port"] == 8080], "explicit HTTP"),
    ("dashboard lost the 429 widget", lambda t: [d["Properties"].update(DashboardBody="{}") for d in of_type(t, "AWS::CloudWatch::Dashboard").values()], "RejectedCapacity"),
    ("output renamed", lambda t: t["Outputs"].update(PublicUrl=t["Outputs"].pop("PublicAlbDns")), "PublicAlbDns"),
    ("debug re-opened the old way", lambda t: _container(t, "Gateway")["Environment"].append({"Name": "EXPOSE_DEBUG", "Value": "true"}), "diagnostic"),
    ("S3 write granted", lambda t: next(iter(of_type(t, "AWS::IAM::Policy").values()))["Properties"]["PolicyDocument"]["Statement"].append({"Action": "s3:PutObject", "Effect": "Allow", "Resource": "*"}), "S3 write"),
    ("deployment rollback removed", lambda t: [s["Properties"]["DeploymentConfiguration"].pop("DeploymentCircuitBreaker") for s in of_type(t, "AWS::ECS::Service").values()], "circuit breaker"),
    ("two gateways without shared seats", lambda t: _container(t, "Gateway").update(Environment=[e for e in _container(t, "Gateway")["Environment"] if e["Name"] != "REDIS_URL"]), "shared seats"),
    ("Redis opened to the internet", lambda t: [r["Properties"].update(CidrIp="0.0.0.0/0") for r in t["Resources"].values() if r["Type"] == "AWS::EC2::SecurityGroupIngress" and r["Properties"].get("FromPort") == 6379], "6379"),
])
def test_sabotage_is_noticed(default_template, label, mutate, expect):
    found = sabotage(default_template, mutate)
    assert any(expect in f for f in found), "{}: not noticed; problems() said {}".format(label, found)


def test_scale_out_two_inference_tasks_doubles_admission_and_routes_by_load():
    t = synth(inference_count=2)
    g = env(containers(t)["Gateway"][0])
    assert g["GATEWAY_SLOTS"] == "4" and g["INFERENCE_TASKS"] == "2"   # gateway admits 4 x 2
    inf_service = [s for s in of_type(t, "AWS::ECS::Service").values()
                   if s["Properties"]["LoadBalancers"][0]["ContainerName"] == "Inference"][0]
    assert inf_service["Properties"]["DesiredCount"] == 2
    tg = [g for g in of_type(t, "AWS::ElasticLoadBalancingV2::TargetGroup").values() if g["Properties"]["Port"] == 8080][0]
    assert {"Key": "load_balancing.algorithm.type", "Value": "least_outstanding_requests"} in tg["Properties"]["TargetGroupAttributes"]
    assert problems(t) == []



def test_default_runs_two_gateways_sharing_seats_in_redis(default_template):
    t = default_template
    gw_service = [s for s in of_type(t, "AWS::ECS::Service").values()
                  if s["Properties"]["LoadBalancers"][0]["ContainerName"] == "Gateway"][0]
    assert gw_service["Properties"]["DesiredCount"] == 2
    assert "REDIS_URL" in env(containers(t)["Gateway"][0])
    cache = next(iter(of_type(t, "AWS::ElastiCache::CacheCluster").values()))["Properties"]
    assert (cache["Engine"], cache["CacheNodeType"], cache["NumCacheNodes"]) == ("redis", "cache.t4g.micro", 1)


def test_single_gateway_without_redis_still_synthesizes():
    t = synth(gateway_count=1, redis="false")
    assert not of_type(t, "AWS::ElastiCache::CacheCluster")
    assert "REDIS_URL" not in env(containers(t)["Gateway"][0])
    assert problems(t) == []


def test_scale_out_range_matches_fargate_quota():
    assert problems(synth(inference_count=16)) == []
    with pytest.raises(ValueError):
        synth(inference_count=17)
