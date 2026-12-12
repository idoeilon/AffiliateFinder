ARG BUILD_FROM=ghcr.io/home-assistant/aarch64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

WORKDIR /app

# ffmpeg לריל האוטומטי. הפונט העברי (Heebo, רישיון OFL) מגיע עם הקוד ב-app/assets/fonts
RUN apk add --no-cache ffmpeg

# app/ נוצרת ע"י scripts/build_addon.py (עותק של הקוד מהשורש)
COPY app/requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir -r /app/requirements.txt

COPY app/ /app/
COPY run.sh /run.sh
RUN chmod a+x /run.sh

CMD ["/run.sh"]
