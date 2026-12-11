# DIA dashboard image for GKE (see k8s/). Stage 1 builds the React app; stage 2 serves it with nginx.
# nginx also forwards /api to the backend (BACKEND_URL), so the browser talks to one address and needs no CORS.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Optional: the backend's address when it is not behind this nginx (e.g. https://<domain>/be).
# Empty: the dashboard calls /api on its own address and nginx forwards it to BACKEND_URL.
ARG VITE_API_BASE_URL=""
RUN npm run build

FROM nginx:1.27-alpine
# The nginx image fills ${PORT} and ${BACKEND_URL} into this template when the container starts.
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
ENV PORT=8080 \
    BACKEND_URL=http://127.0.0.1:8000
EXPOSE 8080
