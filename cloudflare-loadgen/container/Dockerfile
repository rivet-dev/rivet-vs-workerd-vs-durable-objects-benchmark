FROM node:24-slim
WORKDIR /app
COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund
COPY driver.mjs ./
CMD ["sh","-c","ulimit -n 1048576 2>/dev/null || ulimit -n 65536 2>/dev/null; exec node driver.mjs"]
