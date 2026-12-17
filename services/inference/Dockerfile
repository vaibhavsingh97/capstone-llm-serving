# Prebuilt CPU image from the llama.cpp project.
# PIN THIS TAG before the semester starts: replace ":server" with a specific
# build tag (for example ":server-bNNNN") that you have verified loads your
# Qwen3.5 GGUF. A moving tag means two students can get different servers.
#FROM --platform=linux/amd64 ghcr.io/ggml-org/llama.cpp:server
# Verified 2026-12-16: server-b12977 (our native build) is NOT published on ghcr;
# b12973 is the nearest available build, has /app/llama-server, is linux/amd64,
# and accepts every flag in entrypoint.sh. Pinned by digest as well as tag.
FROM --platform=linux/amd64 ghcr.io/ggml-org/llama.cpp:server-b12973@sha256:e386dd5d4767f6494e321f8c8091264c38521ba8f13077c701b3e1c9623a5e60
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
