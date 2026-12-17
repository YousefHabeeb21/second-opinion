# Second Opinion dashboard (docs/design.md C6.3). Node runs only the tools (Vite, tsc, Vitest); the page itself is static.
FROM node:24-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

# make test-web: types, lint, unit tests, and a production build.
FROM deps AS test
COPY . .
CMD ["sh", "-c", "npx tsc --noEmit && npx eslint . && npx vitest run && npx vite build --logLevel warn && echo 'web: all checks passed'"]

# make web: the dev server on :3000 (source is mounted by compose, so edits show up without a rebuild).
FROM deps AS dev
COPY . .
EXPOSE 3000
CMD ["npx", "vite"]
