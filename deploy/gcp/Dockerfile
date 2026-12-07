# syntax=docker/dockerfile:1

# The image the Google Cloud VM runs: the generic `bot` image plus one script that
# fetches the bot's secrets from Secret Manager before starting it. Everything else,
# including the non-root user, the state directory and the stop signal, is inherited.
#
#   docker build --target bot -t pf-helper-bot .                       (repository root)
#   docker build --build-arg BOT_IMAGE=pf-helper-bot -t IMAGE deploy/gcp
#
# deploy-bot.sh runs both. UNVERIFIED on a real VM: see README.md in this directory.

ARG BOT_IMAGE=pf-helper-bot
FROM ${BOT_IMAGE}

# COPY writes as root whatever USER is in force, so the user the bot runs as can read
# the script and cannot change it.
COPY --chmod=0444 entrypoint.py /opt/pf-helper-gcp/entrypoint.py

# The script ends by replacing itself with the command below, so the bot is the process
# that receives the stop signal the base image sets.
ENTRYPOINT ["python", "/opt/pf-helper-gcp/entrypoint.py"]
# Setting ENTRYPOINT clears the CMD inherited from the base image, so it is repeated.
CMD ["pf-helper", "bot"]
