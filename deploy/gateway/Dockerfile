# Шлюз: сборка портала (Vite) + nginx с SPA-роутингом и раздачей API.

FROM node:20-alpine AS build
WORKDIR /portal
COPY portal/package.json portal/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY portal/ .
RUN npm run build

FROM nginx:1.27.4-alpine
COPY deploy/gateway/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /portal/dist /usr/share/nginx/html
EXPOSE 80
