# Sydney Trackwork Map — `trackwork.edwardwebb.org`

Interactive map showing daily planned trackwork for Sydney Trains (`T1`–`T9`), Sydney Metro (`M1`), and Intercity lines (`CCN`, `SCO`, `BMT`) over a rolling 32-day window.

## Files
- `index.html` — Self-contained web app (Leaflet + ArcGIS keyless tiles + embedded fallback data; auto-fetches `./data/trackwork.json` when served over HTTPS/HTTP).
- `data/trackwork.json` — Daily updated trackwork JSON (seeded with verified TfNSW summer 2026–27 notices).
- `scripts/update_trackwork.py` — Fetches **Transport for NSW GTFS-Realtime Alerts v2** (`sydneytrains`, `nswtrains`, `metro`), filters maintenance/trackwork notices, and atomically updates `data/trackwork.json`.
- `deploy/nginx-trackwork.conf` — Nginx virtual host for `trackwork.edwardwebb.org`.
- `deploy/trackwork-update.service` & `.timer` — systemd timer running daily at `04:00 Australia/Sydney`.
- `.github/workflows/update-trackwork.yml` — Optional GitHub Actions alternative for static hosting (e.g., GitHub Pages / Cloudflare Pages).

## 1. Get a free Transport for NSW Open Data API key
1. Sign up at https://opendata.transport.nsw.gov.au/
2. Create an app and subscribe to **Public Transport - Realtime - Alerts - v2**.
3. Copy your API key.

## 2. Deploy on your server (Nginx + systemd timer)
```bash
sudo mkdir -p /var/www/trackwork.edwardwebb.org
sudo cp -r index.html data scripts /var/www/trackwork.edwardwebb.org/
sudo chown -R www-data:www-data /var/www/trackwork.edwardwebb.org

pip3 install -r /var/www/trackwork.edwardwebb.org/scripts/requirements.txt

echo 'TFNSW_API_KEY=your_api_key_here' | sudo tee /etc/trackwork.env
sudo chmod 600 /etc/trackwork.env

sudo cp deploy/trackwork-update.service deploy/trackwork-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now trackwork-update.timer
sudo systemctl start trackwork-update.service

sudo cp deploy/nginx-trackwork.conf /etc/nginx/sites-available/trackwork.edwardwebb.org
sudo ln -s /etc/nginx/sites-available/trackwork.edwardwebb.org /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d trackwork.edwardwebb.org
```

## 3. Or run via cron instead of systemd
```cron
0 4 * * * TFNSW_API_KEY=your_key /usr/bin/python3 /var/www/trackwork.edwardwebb.org/scripts/update_trackwork.py
```

## 4. Note on TfNSW publication horizon
Transport for NSW typically publishes detailed planned trackwork notices around **two weeks in advance**. Dates beyond TfNSW's published horizon appear cleanly as *Schedule Pending* until TfNSW releases them, and the daily updater populates them automatically.
