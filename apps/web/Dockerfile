# Build stage: compile the React SPA
FROM node:22-slim AS builder
WORKDIR /app
RUN npm install -g pnpm
COPY package.json pnpm-lock.yaml ./
# pnpm 10+ blocks unapproved postinstall scripts by default; allow them
# for the trusted deps (Auth0's browser-tabs-lock needs its build to run).
RUN pnpm install --frozen-lockfile --config.dangerously-allow-all-builds=true
COPY . .
RUN pnpm build

# Runtime stage: serve the built static files via nginx
FROM nginx:1.27-alpine
COPY --from=builder /app/dist /usr/share/nginx/html
# SPA fallback — React Router needs all non-asset paths to serve index.html
RUN echo 'server { \
    listen 80; \
    root /usr/share/nginx/html; \
    index index.html; \
    location / { try_files $uri $uri/ /index.html; } \
}' > /etc/nginx/conf.d/default.conf
EXPOSE 80
