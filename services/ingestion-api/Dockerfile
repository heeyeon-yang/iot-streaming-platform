FROM node:20-alpine

ENV NODE_ENV=production
WORKDIR /app

# Lockfile + npm ci: the image gets exactly the dependency versions that were tested.
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

COPY app.js server.js ./

# Matches runAsUser in the Deployment.
USER 10001

EXPOSE 3000

CMD ["node", "server.js"]
