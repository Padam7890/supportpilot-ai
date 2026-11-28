FROM node:22-alpine

WORKDIR /app

ENV NEXT_TELEMETRY_DISABLED=1

RUN apk add --no-cache libc6-compat

COPY package*.json ./

# postinstall copies CSS from node_modules, but the script is not in the image
# until the source tree is copied. Install first, then run it explicitly.
RUN npm ci --ignore-scripts

COPY . .

RUN node scripts/vendor-shadcn-css.mjs

RUN mkdir -p .next && chown -R node:node /app

USER node

EXPOSE 3000

CMD ["sh", "/app/docker-entrypoint.sh"]
