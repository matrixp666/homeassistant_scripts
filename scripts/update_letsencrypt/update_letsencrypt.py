#!/usr/bin/env python
# -*- coding: utf-8 -*-
# script for cronjob to autoupdate letsencrypt certificate
# author: Paul
import os
import socket
import ssl
import subprocess
import sys
import time
import requests
from datetime import datetime

CERT_DOMAIN = 'matrixp.selfhost.co'
CERT_PORT = 8124
HOME_ASSISTANT_IP = '192.168.1.69'
HOME_ASSISTANT_PORT = 8123
SWITCH_ENTITY_ID = 'switch.fritz_box_7490_port_forward_http_server'
RENEW_THRESHOLD_DAYS = 25
CERT_CONNECT_TIMEOUT = 10
# how long to wait for the switch to report 'on' after turning it on, and how
# long to let the router actually apply the forwarding rule afterwards
PORT_FORWARD_WAIT_TIMEOUT = 30
PORT_FORWARD_POLL_INTERVAL = 2
PORT_FORWARD_SETTLE_SECONDS = 5

BASE_URL = f'http://{HOME_ASSISTANT_IP}:{HOME_ASSISTANT_PORT}'


def get_days_left():
    """Return the remaining days of the certificate at CERT_DOMAIN:CERT_PORT.

    Opens a TLS connection (with SNI) and reads the certificate's notAfter
    field. An expired or invalid certificate already fails the handshake; in
    that case 0 is returned so that renewal is triggered.
    """
    context = ssl.create_default_context()
    try:
        with socket.create_connection((CERT_DOMAIN, CERT_PORT), CERT_CONNECT_TIMEOUT) as sock:
            with context.wrap_socket(sock, server_hostname=CERT_DOMAIN) as ssock:
                cert = ssock.getpeercert()
    except ssl.SSLError as exc:
        print(f'TLS handshake with {CERT_DOMAIN}:{CERT_PORT} failed ({exc}); assuming renewal is needed')
        return 0
    except (socket.timeout, OSError) as exc:
        print(f'could not connect to {CERT_DOMAIN}:{CERT_PORT}: {exc}')
        return None

    not_after = cert.get('notAfter')
    if not not_after:
        print(f'certificate for {CERT_DOMAIN}:{CERT_PORT} has no notAfter field')
        return None

    # notAfter format as produced by OpenSSL, e.g. 'Jun  1 12:00:00 2024 GMT'
    expiry_epoch = ssl.cert_time_to_seconds(not_after)
    return int((expiry_epoch - time.time()) // (3600 * 24))


def get_switch_state(session, headers):
    """Return the current state of the port forwarding switch."""
    url = f'{BASE_URL}/api/states/{SWITCH_ENTITY_ID}'
    response = session.get(url, headers=headers)
    response.raise_for_status()
    return response.json()['state']


def set_port_forwarding(session, headers, turn_on):
    """Turn port forwarding on or off."""
    action = 'turn_on' if turn_on else 'turn_off'
    url = f'{BASE_URL}/api/services/switch/{action}'
    response = session.post(url, headers=headers, json={'entity_id': SWITCH_ENTITY_ID})
    response.raise_for_status()
    print(f"port forwarding {'on' if turn_on else 'off'}")


def wait_for_switch_state(session, headers, expected, timeout):
    """Poll the switch until it reports the expected state.

    Returns True once the switch reports `expected`, or False if `timeout`
    seconds elapse first. This only confirms Home Assistant's view of the
    switch, not that the router has actually applied the forwarding rule.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = get_switch_state(session, headers)
        if state == expected:
            return True
        time.sleep(PORT_FORWARD_POLL_INTERVAL)
    return False


def renew_certificate(headers):
    """Renew the certificate. Open port forwarding only for the renewal window
    and always close it again."""
    session = requests.Session()

    state = get_switch_state(session, headers)
    print(f'current state of port 80 forwarding: {state}')

    opened_by_us = False
    try:
        if state == 'off':
            set_port_forwarding(session, headers, turn_on=True)
            opened_by_us = True

            if not wait_for_switch_state(session, headers, 'on', PORT_FORWARD_WAIT_TIMEOUT):
                raise RuntimeError(
                    f'port forwarding did not turn on within {PORT_FORWARD_WAIT_TIMEOUT}s')
            # give the router a moment to actually apply the forwarding rule
            # before certbot starts the ACME challenge on port 80
            time.sleep(PORT_FORWARD_SETTLE_SECONDS)

        subprocess.run(['sudo', 'certbot', 'renew'], check=True)
        print('updated cert with certbot')

        subprocess.run(['sudo', 'systemctl', 'restart', 'nginx'], check=True)
        print('restarted nginx instance')
    finally:
        if opened_by_us:
            # guarantee port forwarding is closed again, even on errors.
            # swallow errors here so a failing turn_off does not mask the
            # original exception that sent us into this finally block.
            try:
                set_port_forwarding(session, headers, turn_on=False)
            except requests.exceptions.RequestException as exc:
                print(f'WARNING: failed to turn off port forwarding: {exc}')

    print('finished updating cert')


def main():
    print(f'Starting lets encrypt update on {datetime.now()}')

    token = os.environ.get('HASS_TOKEN')
    if not token:
        print('environment variable HASS_TOKEN is not set')
        return 1

    headers = {
        'Authorization': f'Bearer {token}',
        'content-type': 'application/json',
    }

    days_left = get_days_left()
    if days_left is None:
        print('could not determine certificate age, aborting')
        return 1

    if days_left < RENEW_THRESHOLD_DAYS:
        try:
            renew_certificate(headers)
        except requests.exceptions.RequestException as exc:
            print(f'error talking to home assistant: {exc}')
            return 1
        except subprocess.CalledProcessError as exc:
            print(f'command {exc.cmd} failed with exit code {exc.returncode}')
            return 1
        except RuntimeError as exc:
            print(f'error during renewal: {exc}')
            return 1
    else:
        print(f'{days_left} days left before update of letsencrypt cert required.')

    return 0


if __name__ == '__main__':
    sys.exit(main())
