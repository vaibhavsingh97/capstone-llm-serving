# Presentation script: what happens to the fifth user?

Talk: 12 minutes, then 3 minutes of questions. Fifteen slides. Vaibhav reads slides 1 to 7 and
Chi Shi reads slides 8 to 15. Read the text under each slide out loud as it is written. Lines
in [square brackets] are actions, not words to say.

Everything needed for the talk works offline:

- Deck to present: `presentation/slides-with-qr.html` (open it in Chrome; fonts are built in,
  no internet needed). Right arrow or space goes forward, left arrow goes back, F is full
  screen, N shows the speaker notes. Backup: `presentation/slides-with-qr.pdf`. These two files
  hold the live QR code and our load balancer address, so they are git-ignored; the committed
  `presentation/slides.html` and `slides.pdf` are the same deck with a placeholder on slide 14.
- Demo backup: `evidence/aws/20261217-1352-redis/fifth-user-demo.txt` (the output of the same demo
  on today's deploy).

Only the live demo on slide 10 needs the internet, because it talks to our AWS load balancer.
If the network does not work, we show the backup file instead.

Every measured number in this script comes from our measured deploy (`evidence/aws/20261216-2242/`);
the demo and Redis numbers come from today's 2-gateway deploy (`evidence/aws/20261217-1352-redis/`).

## Before class (about 60 minutes before)

1. Run the readiness check. It must say READY.
   ```bash
   cd capstone-llm-serving && source info7375.env
   .venv/bin/python scripts/preflight.py --url "http://$ALB_DNS" --expect-public --expect-slots 4
   ```
2. Open four windows: `presentation/slides-with-qr.html` in Chrome, the chat UI (`http://$ALB_DNS/`) in
   a second tab with one or two saved chats already in its sidebar, a terminal with
   `info7375.env` already sourced, and `evidence/aws/20261217-1352-redis/fifth-user-demo.txt` in an
   editor (backup).
3. Do not deploy anything on the day. Never run the collapse load test during the talk.

## Timing at a glance

| Time | Speaker | Slide |
|---|---|---|
| 0:00 to 0:40 | Vaibhav | 1. The question |
| 0:40 to 1:20 | Vaibhav | 2. The problem: what the starter does to the fifth person |
| 1:20 to 2:30 | Vaibhav | 3. Architecture: how it runs on AWS |
| 2:30 to 3:00 | Vaibhav | 4. What we kept from the class stack, and what we changed |
| 3:00 to 4:00 | Vaibhav | 5. Inside the gateway: six checks on every request |
| 4:00 to 5:00 | Vaibhav | 6. Distributed state: shared seats in Redis and the fan-out |
| 5:00 to 5:45 | Vaibhav | 7. Starter vs ours: everything we improved |
| 5:45 to 6:30 | Chi Shi | 8. What we measured on AWS |
| 6:30 to 7:10 | Chi Shi | 9. Load tests in detail |
| 7:10 to 8:45 | Chi Shi | 10. What happened to the fifth user (with live demo) |
| 8:45 to 9:25 | Chi Shi | 11. Break tests: what we ran and found |
| 9:25 to 9:50 | Chi Shi | 12. Design patterns from the course |
| 9:50 to 10:35 | Chi Shi | 13. How we would scale it, and our limits |
| 10:35 to 11:20 | Chi Shi | 14. Try it: QR code to the chat UI |
| 11:20 to 11:35 | Chi Shi | 15. Thank you |
| 11:35 to 15:00 | Both | Questions (about 25 seconds spare before 12:00) |

---

## Slide 1. The question (Vaibhav, 0:00 to 0:40)

[Slide 1 is on the screen. Point at the five numbers at the bottom when you mention them.]

Hi everyone, I am Vaibhav and this is Chi Shi. Our project is a small chat assistant called
Little's, built on the Week 12 stack. Our question is on the slide: the model server has four
slots, so what happens to the fifth person who sends a message? Our answer is that they get a
429 in about 40 milliseconds, with a Retry-After header, and the four people already being
served do not slow down. These five numbers at the bottom are the short version of our talk.

[Next slide.]

## Slide 2. The problem: what the starter does to the fifth person (Vaibhav, 0:40 to 1:20)

[Point at the left card, then the right card.]

First, the problem. We ran the class starter gateway on our own machine with eight requests at
once. All eight got a 200, but requests five to eight took 14.2 seconds instead of 7.2, because
they were quietly waiting in llama-server's queue. In the instructor's run on AWS, 30 requests
in a minute gave 10 answers and 20 timeouts after 60 seconds. So our goal was simple: when all
four seats are taken, say no right away, and keep the four people being served at full speed.

[Next slide.]

## Slide 3. Architecture: how it runs on AWS (Vaibhav, 1:20 to 2:30)

[Point at the boxes from left to right, then at the orange Redis box.]

Here is how it runs on AWS. It is one CDK stack, and one cdk deploy builds all of it in about
seven minutes. On the left is our chat UI. It runs in the browser and keeps saved chats and
search there, so no conversation is stored on the server.

Requests come in through the public load balancer, which is the only public address, on port 80
with a 60 second idle timeout. Behind it are two copies of our gateway, small Fargate tasks
running FastAPI, and this is where all of our logic lives.

The gateway reaches the model through an internal load balancer on port 8080 that only the
gateway can reach. The model task has 4 vCPUs and 8 GB, and no GPU. A small container copies
the model from S3 in about 3.4 seconds, and then llama-server serves it with four slots.

[Next slide.]

## Slide 4. What we kept from the class stack, and what we changed (Vaibhav, 2:30 to 3:00)

[Point at the left card, then the orange card.]

We kept the class stack recognizable. The names, the network, the two load balancers, the model
fetcher and the sizing are all the same, and the whole stack change is 141 lines added and 5
removed. The main changes are that settings are checked when the stack is built, the gateway
gets its seat count from the same setting as llama-server's slots, both services roll back on
their own if a deploy fails, and we added a small Redis node so two gateways can share the
seats.

[Next slide.]

## Slide 5. Inside the gateway: six checks on every request (Vaibhav, 3:00 to 4:00)

[Point at checks 1 to 3, then 4, then 5, then 6, then the box at the bottom.]

Inside the gateway, every request goes through six checks in order, and the first one that
fails answers right away. The first three check the size, strip chat-template control tokens so
nobody can forge a system turn, and make sure the prompt fits in one slot. Check 4 is a circuit
breaker: after three model failures in a row, we answer 503 for 10 seconds instead of letting
requests wait to fail.

Check 5 is the one for our question. There is exactly one seat per model slot, and when all
four are taken, the fifth request gets a 429 right here and never reaches the model. Check 6 is
the token bucket from Week 10, which keeps things fair between users. At the end, finalize runs
exactly once and gives the seat back, even if the user disconnects.

[Next slide.]

## Slide 6. Distributed state: shared seats in Redis and the fan-out (Vaibhav, 4:00 to 5:00)

[Point at the two gateways, then the Redis box, then the cards on the right.]

This is the distributed part. We run two gateways, and they share one set of four seats in
Redis. Taking a seat is a single Lua script that runs inside Redis: it removes seats older than
300 seconds and takes a seat only if fewer than four are taken, all in one atomic step, so two
gateways can never both take the last seat. If a gateway crashes while holding seats, they
expire on their own, and if Redis cannot be reached we refuse with a 503 instead of guessing.

The second pattern is fan-out from Week 5. Every gateway publishes each finished or refused
request on a Redis channel, and every gateway subscribes. That way Retry-After and our metrics
reflect the whole cluster, not just one gateway. We deployed it on AWS today: 8 requests
through the load balancer, spread over both gateways, gave exactly 4 admitted and 4 refused
with a 429 in 77 milliseconds, and both gateways refused some of them.

[Next slide.]

## Slide 7. Starter vs ours: everything we improved (Vaibhav, 5:00 to 5:45)

[Point at the orange first row, go down the table, then the orange last row.]

This slide puts everything we improved side by side. Under overload, the starter queued the
fifth request and the class run ended with 504s. Ours answers 429 in 42 milliseconds, and the
model queue stays at zero. The starter accepted 1,500 output tokens, sent an error and then a
done event when a stream failed, and left a debug endpoint open that shows other users'
requests. We cap output at 512, always send exactly one final event, and close the debug
endpoints. We also added the circuit breaker and real quotas, in the leak test the class filter
leaked 4 times out of 18 while ours leaked none, and we can now run more than one gateway
safely. Now Chi Shi will show the numbers.

[Next slide. Chi Shi takes over.]

## Slide 8. What we measured on AWS (Chi Shi, 5:45 to 6:30)

[Point at 13.4 and 5.1, then 40.6, then 0.098, then the table.]

Thanks, Vaibhav. These numbers are from our final deploy on AWS. One request alone gets 13.4
tokens per second. With all four slots busy, each gets 5.1, because they share the same four
vCPUs.

The number that matters is W, the time for one answer when every seat is busy: 40.6 seconds.
With Little's Law, four seats divided by 40.6 seconds is 0.098 answers per second, about six a
minute. We used that to set both load tests: containment at 42 percent of capacity, and
collapse at 2.5 times capacity.

[Next slide.]

## Slide 9. Load tests in detail (Chi Shi, 6:30 to 7:10)

[Point at the collapse row, then the two cards.]

We ran both class load tests again today on the two-gateway deploy. Inside capacity, the
containment test sent 10 requests over four minutes, and all 10 were answered, with a median of
11.5 seconds. Over capacity, the collapse test sent 16 requests in one minute: 8 were answered
and 8 got a 429 in about 27 milliseconds, with no 5xx errors, and the system was idle again
right after. The single-gateway run on December 16 looked the same, with 9 answered and 6
refused.

[Next slide.]

## Slide 10. What happened to the fifth user (with live demo) (Chi Shi, 7:10 to 8:45)

[Point at the squares, then the two cards.]

So what happened to the fifth user? In the collapse test, the blue squares were answered and
the orange ones got a fast no. The starter, in the instructor's run, gave 20 timeouts and took
minutes to drain.

Now I will show it live.

[Switch to the terminal and run:]

```bash
python3 scripts/fifth_user_demo.py --url "http://$ALB_DNS"
```

[Say each step as it shows up. The demo takes about 45 seconds.]

The script fills the four seats. Then person five gets a 429 in a few tens of milliseconds.
Then one seat stops, and person five's retry gets a real answer. On today's two-gateway deploy,
the 429 came back in 29 milliseconds.

[If the network does not work, stay on this slide and open `evidence/aws/20261217-1352-redis/fifth-user-demo.txt`. Do not run the collapse test during the talk.]

[Next slide.]

## Slide 11. Break tests: what we ran and found (Chi Shi, 8:45 to 9:25)

[Point at rows A to D, then the four rows marked Ours.]

We also broke it on purpose. A to D are the class scenarios, and the last four are our own
tests. Slot exhaustion gave fast 429s instead of a hidden queue. Long prompts showed a real
limit: three long prompts at once could not start within 60 seconds, so the load balancer cut
them, but the seats were freed. When the model server was down, the circuit breaker refused
requests in about a millisecond, when a user presses Stop, the seat is free again in a third of
a second, and we found that a user could forge a system turn by typing control tokens. We now
strip them, so the model kept its name, but it still repeated part of the attack, which is why
we never put anything secret in the prompt.

[Next slide.]

## Slide 12. Design patterns from the course (Chi Shi, 9:25 to 9:50)

[Point at the orange rows: Fan-out, Atomic conditional write, Bulkhead and Admission control.]

Every design idea here comes from the course, and this table shows where each one lives in our
code, from Strategy and Factory in Week 1, to fan-out in Week 5 and the atomic conditional
write in Week 6 that we now run in Redis, to idempotent cleanup in Week 11 and admission
control from the midterm. We did not add Repository, Saga or Outbox, because nothing needs
durable state.

[Next slide.]

## Slide 13. How we would scale it, and our limits (Chi Shi, 9:50 to 10:35)

[Point at the table, then the list of limits.]

Scaling uses the same math: slots needed equals arrival rate times W, and we keep seats at most
80 percent busy. So 0.25 requests per second needs 10.2 slots, which is 4 tasks, about 79 cents
an hour for the model servers. We have not measured two tasks yet.

Our limits: the seats live in one Redis node, so if it is down we refuse with a 503, quotas are
still counted per gateway, the user_id is only a label, several long prompts at the same moment
can time out, and Fargate picks the CPU, so we re-measure after each deploy.

Before we finish, one more thing.

[Next slide.]

## Slide 14. Try it: QR code to the chat UI (Chi Shi, 10:35 to 11:20)

[Leave the QR code on screen for about 20 seconds before moving on.]

You can try it yourself. Scan this code with your phone camera, and it opens our chat UI on
AWS. Ask it something short. If you get a 429 card, press Retry for me, and it sends your
message again when a seat should be free. Please do not type anything private, because this is
plain HTTP. When the TA load test starts, we will ask everyone to stop.

[Next slide.]

## Slide 15. Thank you (Chi Shi, 11:20 to 11:35)

So the fifth person quickly gets told to try again, and the four people already being served do
not notice anything. Thank you, and we are happy to take questions.

---

## Questions (both, 12:00 to 15:00)

Keep each answer to two or three sentences, and offer the file that backs it up. Full answers
are in `presentation/QA.md`.

| Topic | Who answers |
|---|---|
| Gateway, the six checks, Little's Law, capacity numbers | Vaibhav |
| Circuit breaker, quotas, design patterns and which week they come from | Vaibhav |
| The demo, the load tests, scaling, cost, limits | Chi Shi |
| Safety filter and the leak test | Chi Shi |

If nobody knows an answer, say: "We did not measure that, so we do not want to guess."

### Prepared answer: "What happens if Redis goes down?" (Vaibhav)

Redis holds the seats for both gateways, so if it is unreachable we refuse with a 503 and a
Retry-After instead of guessing the count. We chose to fail closed, because letting everyone in
would bring back the hidden queue and the 504s. A gateway that crashes while holding seats loses
them after 300 seconds, because every seat has an expiry time. One Redis node is a single point
of failure for admission, and the next step would be a replicated Redis or DynamoDB conditional
writes from Week 6.

### Prepared answer: "Where does your system sit on the CAP theorem?" (Vaibhav)

It depends on the piece of state. The seats are consistent first: if a gateway cannot reach
Redis, it refuses with a 503 instead of guessing, because letting a fifth person in would bring
back the hidden queue. The quotas and the fan-out statistics choose availability: each gateway
keeps answering, and they can be slightly off for a while. Our weak spot is that the seats live in
one Redis node. The next steps would be to split the capacity during a partition, two seats per
gateway, so we stay safe and still available, and to run Redis in two availability zones,
accepting a short window of over-admission during a failover. When nothing is broken, the cost of
consistency is one Redis round trip of about a millisecond per request.

### Prepared answer: "Why fan-out, and not just one gateway?" (Chi Shi)

Two gateways mean one can fail without taking the service down, but then each gateway only sees
its own traffic. With the fan-out, every gateway publishes each finished or refused request on a
Redis channel and every gateway subscribes, so Retry-After and our metrics cover the whole
cluster. It is statistics only, so a lost message never changes who gets a seat.

## If something goes wrong

| Problem | What to do |
|---|---|
| The venue network blocks AWS | Stay on slide 10 and read the backup file `evidence/aws/20261217-1352-redis/fifth-user-demo.txt` |
| The demo says "DID NOT GO AS EXPECTED" | Someone else is using the seats, maybe classmates or a load test. Use the backup file |
| Preflight is NOT READY before class | If `/ready` says `loading`, wait 2 minutes. If it says `capacity_check: mismatch`, do not redeploy; tell the TA and use the measured numbers in `docs/LOAD-TEST-HANDOFF.md` |
| A classmate floods the chat UI | That is the feature. Open `/metrics` and show the 429 count going up |
| An answer is slow | It is a 2B model on 4 CPU cores: about 5 tokens per second each with 4 people, 13 alone |
| Chrome is not available | Open `presentation/slides.pdf` in any PDF viewer |

## Around the load test

1. When our talk ends, ask classmates to stop testing. Check that `/metrics` shows
   `"drained": true` before the load test starts, so the containment test sees only 2xx
   responses.
2. After the load test, and only with team approval, save evidence, then follow
   `docs/RUNBOOK.md` "Post-test cleanup checklist": `cd cdk && cdk destroy LlmServingStack --force`,
   then check that no load balancer, NAT gateway or ECS service is left.
