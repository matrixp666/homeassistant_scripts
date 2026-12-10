# Script for automatically updating letsencrypt certificate

prerequisites:
 * Router is a Fritzbox with preconfigured port forwarding for your hass installation and port 80
 * nginx is configured as reverse proxy for hass installation
 * REST API of hass installation is activated
 * access token is created in hass installation and provided via the `HASS_TOKEN` environment variable
 * `requests` is installed: `pip install -r requirements.txt`
 * this python script runs as cronjob

The token is read from the environment, so set it in the cron environment, e.g.:

```
HASS_TOKEN=your_token_here /usr/bin/python /home/pi/config/update_letsencrypt.py
```

