# ---- build the UI
FROM node:20-slim AS ui
WORKDIR /ui
COPY agent/ui/package*.json ./
RUN npm ci
COPY agent/ui/ ./
RUN npm run build

# ---- runtime
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000 DATA_DIR=/data HOME=/home/app DISABLE_EXTRACT=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent/ agent/
COPY db/ db/
COPY SAP_S4HANA_Public_Cloud_L4_Plan_and_User_Stories_Sample.xlsx .
COPY --from=ui /ui/dist agent/ui/dist
RUN useradd -u 1000 -m -d /home/app app && mkdir -p /data && chown -R app /data /home/app
USER 1000
EXPOSE 8000
CMD ["python", "agent/server.py"]
