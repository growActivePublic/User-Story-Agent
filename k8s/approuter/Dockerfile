FROM node:22-slim
WORKDIR /app
RUN npm init -y >/dev/null && npm install --omit=dev @sap/approuter@23.5.0 && chown -R node /app
USER node
ENV PORT=5000
EXPOSE 5000
# xs-app.json is mounted from the ConfigMap (see approuter.yaml); "destinations" comes from the environment.
CMD ["node", "node_modules/@sap/approuter/approuter.js"]
