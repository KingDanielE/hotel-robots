FROM python:3.12-slim
WORKDIR /app
COPY server.py _core.py hotel.py ./
ENV ATLANTIC_LIFT_HOST=0.0.0.0 ATLANTIC_LIFT_PORT=8420
EXPOSE 8420
CMD ["python3", "server.py"]
