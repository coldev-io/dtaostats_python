# The site is static files; the only software in the image is nginx itself.
# nginx Docker Official Image (stable, Alpine, slim), pinned by digest.
FROM nginx:1.30.8-alpine-slim@sha256:e9eaa7298465eab06d618c51556fdcf3fb5061f9ff40bd28ee898fbd7ee7f900

COPY nginx/nginx.conf /etc/nginx/nginx.conf
COPY nginx/site.conf.template /etc/nginx/templates/site.conf.template
# The image's entrypoint runs these two in the order of their numbers, around its own step 20 that fills in the template.
COPY nginx/data-source.envsh /docker-entrypoint.d/18-data-source.envsh
COPY nginx/start-line.sh /docker-entrypoint.d/90-start-line.sh
# The entrypoint skips a script that is not executable. Setting the mode here works with every builder and does
# not depend on the modes of the checkout (COPY --chmod needs BuildKit).
RUN chmod 755 /docker-entrypoint.d/18-data-source.envsh /docker-entrypoint.d/90-start-line.sh
COPY site /srv/site
COPY sample /srv/sample

# The image's entrypoint writes the filled-in site.conf to /tmp and stays silent, so the log starts with our line.
# Without DATA_URL the image asks no other server for anything; docker-compose.yml sets the default source.
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp \
    NGINX_ENTRYPOINT_QUIET_LOGS=1

USER nginx
EXPOSE 8080
