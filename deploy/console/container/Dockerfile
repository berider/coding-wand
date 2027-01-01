# The image of Wand's console: the service alone, with no Bot and no CLI. `setup` beside this file builds it from a
# directory that it makes itself, with the two packages of one commit under console/, and VERSION, the commit's name.
# The build installs nothing and runs no command: the service needs only Python's standard library.
ARG BASE=python:3.12-slim
FROM ${BASE}
ARG APP_UID=61000

# The same as in the unit of the installation without a container (deploy/console/coding-wand-console.service.in): no
# byte code is written, nothing is imported from the working directory (the service can write there), and the service
# has no home.
ENV HOME=/nonexistent \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONSAFEPATH=1 \
    PYTHONPATH=/app/console

# These files are root's, and the service doesn't run as root. The service reads VERSION to say which version it is.
COPY VERSION /app/VERSION
COPY console /app/console

WORKDIR /data
# A number without a name. Nothing in the image belongs to it, and /data is the only thing it owns, on the host.
USER ${APP_UID}:${APP_UID}
CMD ["python3", "-m", "zcb_console", "serve", "--dir", "/data"]
