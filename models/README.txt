Put GGUF model files here for local development (see README.md "Setup").
*.gguf files are git-ignored and excluded from Docker build contexts.

The deployed system does NOT read this folder. It reads the model from S3
(see docs/RUNBOOK.md and scripts/seed.py).
