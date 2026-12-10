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

BASE_URL = 'http://{0}:{1}'.format(HOME_ASSISTANT_IP, HOME_ASSISTANT_PORT)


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
        print('TLS handshake with {0}:{1} failed ({2}); assuming renewal is needed'.format(
            CERT_DOMAIN, CERT_PORT, exc))
        return 0
    except (socket.timeout, OSError) as exc:
        print('could not connect to {0}:{1}: {2}'.format(CERT_DOMAIN, CERT_PORT, exc))
        return None

    not_after = cert.get('notAfter')
    if not not_after:
        print('certificate for {0}:{1} has no notAfter field'.format(CERT_DOMAIN, CERT_PORT))
        return None

    # notAfter format as produced by OpenSSL, e.g. 'Jun  1 12:00:00 2024 GMT'
    expiry_epoch = ssl.cert_time_to_seconds(not_after)
    return int((expiry_epoch - time.time()) // (3600 * 24))


def get_switch_state(session, headers):
    """Return the current state of the port forwarding switch."""
    url = '{0}/api/states/{1}'.format(BASE_URL, SWITCH_ENTITY_ID)
    response = session.get(url, headers=headers)
    response.raise_for_status()
    return response.json()['state']


def set_port_forwarding(session, headers, turn_on):
    """Turn port forwarding on or off."""
    action = 'turn_on' if turn_on else 'turn_off'
    url = '{0}/api/services/switch/{1}'.format(BASE_URL, action)
    response = session.post(url, headers=headers, json={'entity_id': SWITCH_ENTITY_ID})
    response.raise_for_status()
    print('port forwarding {0}'.format('on' if turn_on else 'off'))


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
    print('current state of port 80 forwarding: {0}'.format(state))

    opened_by_us = False
    try:
        if state == 'off':
            set_port_forwarding(session, headers, turn_on=True)
            opened_by_us = True

            if not wait_for_switch_state(session, headers, 'on', PORT_FORWARD_WAIT_TIMEOUT):
                raise RuntimeError(
                    'port forwarding did not turn on within {0}s'.format(PORT_FORWARD_WAIT_TIMEOUT))
            # give the router a moment to actually apply the forwarding rule
            # before certbot starts the ACME challenge on port 80
            time.sleep(PORT_FORWARD_SETTLE_SECONDS)

        subprocess.run(['sudo', 'certbot', 'renew'], check=True)
        print('updated cert with certbot')

        subprocess.run(['sudo', 'systemctl', 'reload', 'nginx'], check=True)
        print('reloaded nginx instance')

        subprocess.run(['sudo', 'systemctl', 'restart', 'nginx'], check=True)
        print('restarted nginx instance')
    finally:
        if opened_by_us:
            # guarantee port forwarding is closed again, even on errors
            set_port_forwarding(session, headers, turn_on=False)

    print('finished updating cert')


def main():
    print('Starting lets encrypt update on {0}'.format(datetime.now()))

    token = os.environ.get('HASS_TOKEN')
    if not token:
        print('environment variable HASS_TOKEN is not set')
        return 1

    headers = {
        'Authorization': 'Bearer {0}'.format(token),
        'content-type': 'application/json',
    }

    days_left = get_days_left()
    if days_left is None:
        print('could not determine certificate age, aborting')
        return 1

    if days_left < RENEW_THRESHOLD_DAYS:
        try:
            renew_certificate(headers)
        except requests.RequestException as exc:
            print('error talking to home assistant: {0}'.format(exc))
            return 1
        except subprocess.CalledProcessError as exc:
            print('command {0} failed with exit code {1}'.format(exc.cmd, exc.returncode))
            return 1
        except RuntimeError as exc:
            print('error during renewal: {0}'.format(exc))
            return 1
    else:
        print('{0} days left before update of letsencrypt cert required.'.format(days_left))

    return 0


if __name__ == '__main__':
    sys.exit(main())
