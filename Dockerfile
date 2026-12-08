FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    wget \
    && wget -q https://download.tsi.telecom-paristech.fr/gpac/new_builds/linux64/gpac/gpac_2.4-rev0-g6283167-master_amd64.deb \
    && apt-get install -y --no-install-recommends ./gpac_2.4-rev0-g6283167-master_amd64.deb \
    && rm -f gpac_2.4-rev0-g6283167-master_amd64.deb \
    && apt-get purge -y wget && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 10000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "10000"]
