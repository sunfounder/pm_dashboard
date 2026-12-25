
import threading
import logging
from os import listdir, path, remove
import copy
import re

import flask
from flask import request, send_from_directory
from flask_cors import CORS, cross_origin
from importlib.resources import files as resource_files
from werkzeug.serving import make_server

from .data_logger import DataLogger
from .database import Database
from .utils import log_error
import logging
from sf_rpi_status import get_disks, get_ips # deprecated
from sf_rpi_status import shutdown as __shutdown__
from sf_rpi_status import reboot as __reboot__

DEBUG_LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
AVAILABLE_OLED_PAGES = []
AVAILABLE_PIPOWER5_EVENT = [
    "battery_activated",
    "low_battery",
    "power_disconnected",
    "power_restored",
    "power_insufficient",
    "battery_critical_shutdown",
    "battery_voltage_critical_shutdown",
]

__package_name__ = __name__.split('.')[0]
__log_path__ = '/var/log/pironman5'
__www_path__ = str(resource_files(__package_name__).joinpath('www'))
__api_prefix__ = '/api/v1.0'
__host__ = '0.0.0.0'
__port__ = 34001
__log__ = None
__restart_service__ = lambda: None

__db__ = None
__data_logger__ = None
__app__ = flask.Flask(__name__, static_folder=__www_path__)

__app__.logger.setLevel(logging.WARN)
logging.getLogger('werkzeug').setLevel(logging.ERROR)

# CORS: same-origin only by default; optional allow-list via config['system']['cors_origins']
__cors__ = CORS(__app__, origins=[])
__app__.config['CORS_ORIGINS'] = []
__app__.config['CORS_HEADERS'] = 'Content-Type'
__device_info__ = {}
__mqtt_connected__ = False
__enable_history__ = False
DEFAULT_VIRTUAL_INTERFACE_PREFIXES = ['veth', 'br-', 'docker', 'virbr', 'vmnet']

__read_data__ = lambda: {}
__get_ip_data__ = lambda: {}
__read_config__ = lambda: {}
__on_config_changed__ = lambda config: None
__test_smtp__ = lambda: False
__play_pipower5_buzzer__ = lambda: None

def on_mqtt_connected(client, userdata, flags, rc):
    global __mqtt_connected__
    if rc==0:
        __mqtt_connected__ = True
    else:
        __mqtt_connected__ = False

def _safe_log_file(name):
    '''Resolve a log filename safely inside __log_path__.
    Returns the full path, or None if the name is not a plain log file name.'''
    if not isinstance(name, str) or name == "":
        return None
    if name in (".", "..") or name != path.basename(name):
        return None
    log_root = path.realpath(__log_path__)
    full = path.realpath(path.join(log_root, name))
    if path.commonpath([log_root, full]) != log_root:
        return None
    return full

def _get_log(name, line_count=100, filter=[], level="INFO"):
    file_path = _safe_log_file(name)
    if file_path is None or path.exists(file_path) == False:
        return False
    with open(file_path, 'r') as f:
        lines = f.readlines()
        lines = lines[-line_count:]
        data = []
        for line in lines:
            check = True
            if len(filter) > 0:
                for f in filter:
                    if f in line:
                        break
                else:
                    check = False
            log_level = DEBUG_LEVELS.index(level)
            current_log_level = DEBUG_LEVELS.index(get_log_level(line))
            if current_log_level < log_level:
                check = False
            if check:
                data.append(line)
        return data

def _test_mqtt(config, timeout=5):
    global __mqtt_connected__
    import paho.mqtt.client as mqtt
    from socket import gaierror
    import time
    __mqtt_connected__ = None
    client = mqtt.Client()
    client.on_connect = on_mqtt_connected
    client.username_pw_set(config['username'], config['password'])
    try:
        client.connect(config['host'], config['port'])
    except gaierror:
        return False, "Connection failed, Check hostname and port"
    timestart = time.time()
    while time.time() - timestart < timeout:
        client.loop()
        if __mqtt_connected__ == True:
            return True, None
        elif __mqtt_connected__ == False:
            return False, "Connection failed, Check username and password"
    return False, "Timeout"

def get_log_level(line):
    for level in DEBUG_LEVELS:
        if f"[{level}]" in line:
            return level
    return 'INFO'

# Host dashboard page
@__app__.route('/')
@cross_origin()
def dashboard():
    return send_from_directory(__app__.static_folder, 'index.html')

# Host dashboard css
@__app__.route('/index.css')
@cross_origin()
def dashboard_css():
    return send_from_directory(__app__.static_folder, 'index.css')

# Host favicon
@__app__.route('/favicon.ico')
@cross_origin()
def favicon():
    return send_from_directory(__app__.static_folder, 'favicon.ico')

# Host static files for dashboard page
@__app__.route('/static/<path:path>')
@cross_origin()
def serve_static(path):
    return send_from_directory(f"{__app__.static_folder}/static", path)

# host API
@__app__.route(f'{__api_prefix__}/get-api-info')
@cross_origin()
def get_api_info():
    from .version import __version__ as dashboard_version

    device_info = __device_info__ or {}

    return {
        "status": True,
        "data": {
            "api_version": __api_prefix__.rsplit("/v", 1)[-1],
            "dashboard_version": dashboard_version,
            "device_software_version": device_info.get("version"),
            "device_id": device_info.get("id"),
            "schema_version": "1.0",
        },
    }


@__app__.route(f'{__api_prefix__}/get-version')
@cross_origin()
def get_version():
    return {"status": True, "data": __device_info__['version']}

@__app__.route(f'{__api_prefix__}/get-device-info')
@cross_origin()
def get_device_info():
    return {"status": True, "data": __device_info__}

@__app__.route(f'{__api_prefix__}/test')
@cross_origin()
def test():
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/test-mqtt')
@cross_origin()
def test_mqtt():
    host = request.args.get("host")
    port = request.args.get("port")
    username = request.args.get("username")
    password = request.args.get("password")
    mqtt_config = {}
    data = None
    status = True
    error = None
    if host is None:
        status = False
        error = "[ERROR] host not found"
    elif port is None:
        status = False
        error = "[ERROR] port not found"
    elif username is None:
        status = False
        error = "[ERROR] username not found"
    elif password is None:
        status = False
        error = "[ERROR] password not found"
    else:
        mqtt_config['host'] = host
        mqtt_config['port'] = int(port)
        mqtt_config['username'] = username
        mqtt_config['password'] = password
        result = _test_mqtt(mqtt_config)
        data = {
            "status": result[0],
            "error": result[1]
        }
        status = True
    result = {"status": status}
    if status:
        result['data'] = data
    else:
        result['error'] = error
    return result

@__app__.route(f'{__api_prefix__}/get-data')
@cross_origin()
def get_data():
    try:
        if __enable_history__ == False:
            data = __data_logger__.get_data()
        else:
            num = request.args.get("n")
            if num is None:
                num = 1
            else:
                num = int(num)
            data = __db__.get("history", n=num)
        return {"status": True, "data": data}
    except Exception as e:
        return {"status": False, "error": str(e)}

@__app__.route(f'{__api_prefix__}/get-history')
@cross_origin()
def get_history():
    try:
        if __enable_history__ == False:
            data = __data_logger__.get_data()
        else:
            num = request.args.get("n")
            if num is None:
                num = 1
            else:
                num = int(num)
            data = __db__.get("history", n=num)
        return {"status": True, "data": data}
    except Exception as e:
        return {"status": False, "error": str(e)}

@__app__.route(f'{__api_prefix__}/get-time-range')
@cross_origin()
def get_time_range():
    try:
        if __enable_history__:
            start = request.args.get("start")
            end = request.args.get("end")
            key = request.args.get("key")
            if key is None or key.strip() == "":
                key = "*"
            elif not re.match(r'^[A-Za-z0-9_]+(\s*,\s*[A-Za-z0-9_]+)*$', key):
                return {"status": False, "error": "[ERROR] invalid key"}
            data = __db__.get_data_by_time_range("history", start, end, key)
            return {"status": True, "data": data}
        else:
            return {"status": False, "error": "History is not enabled"}
    except Exception as e:
        return {"status": False, "error": str(e)}

def _mask_sensitive(data):
    '''Mask values of sensitive config keys (password/psk/secret/token).'''
    if isinstance(data, dict):
        masked = {}
        for k, v in data.items():
            if isinstance(k, str) and k.lower().endswith(('password', 'psk', 'secret', 'token')) and v not in (None, ''):
                masked[k] = '******'
            else:
                masked[k] = _mask_sensitive(v)
        return masked
    if isinstance(data, list):
        return [_mask_sensitive(item) for item in data]
    return data

@__app__.route(f'{__api_prefix__}/get-config')
@cross_origin()
def get_config():
    return {"status": True, "data": _mask_sensitive(__read_config__())}

@__app__.route(f'{__api_prefix__}/get-log-list')
@cross_origin()
def get_log_list():
    log_files = listdir(__log_path__)
    return {"status": True, "data": log_files}

@__app__.route(f'{__api_prefix__}/get-log')
@cross_origin()
def get_log():
    filename = request.args.get("filename")
    filter = request.args.get("filter")
    level = request.args.get("level")
    lines = request.args.get("lines")
    if filename is None:
        return {"status": False, "error": "[ERROR] file not found"}
    if lines is None:
        lines = 100
    else:
        lines = int(lines)
    if filter is not None:
        filter = filter.split(',')
    else:
        filter = []
    if level is None:
        level = "INFO"
    else:
        if level not in DEBUG_LEVELS:
            return {"status": False, "error": f"[ERROR] level {level} not found"}
    content = _get_log(filename, lines, filter, level)
    if content is False:
        return {"status": False, "error": f"[ERROR] file {filename} not found"}
    return {"status": True, "data": content}

@__app__.route(f'{__api_prefix__}/get-default-on')
@cross_origin()
def get_default_on():
    default_on = __db__.get("history", "default_on")
    return {"status": True, "data": default_on}

# deprecated
@__app__.route(f'{__api_prefix__}/get-disk-list')
@cross_origin()
def get_disk_list():
    return {"status": True, "data": get_disks()}

# deprecated
@__app__.route(f'{__api_prefix__}/get-network-interface-list')
@cross_origin()
def get_network_interface_list():
    prefixes = tuple(__config__.get('system', {}).get('virtual_interface_prefixes', DEFAULT_VIRTUAL_INTERFACE_PREFIXES))
    interfaces = list(get_ips(exclude_prefixes=prefixes or None).keys())
    return {"status": True, "data": interfaces}

@__app__.route(f'{__api_prefix__}/set-virtual-interface-prefixes', methods=['POST'])
@cross_origin()
def set_virtual_interface_prefixes():
    prefixes = request.json.get("prefixes")
    if not isinstance(prefixes, list) or not all(isinstance(prefix, str) for prefix in prefixes):
        return {"status": False, "error": "[ERROR] prefixes must be a list of strings"}
    __on_config_changed__({'system': {'virtual_interface_prefixes': prefixes}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-temperature-unit', methods=['POST'])
@cross_origin()
def set_temperature_unit():
    unit = request.json["unit"]
    unit = unit.upper()
    if unit not in ['C', 'F']:
        return {"status": False, "error": f"[ERROR] temperature unit {unit} not found, available units: C, F"}
    __on_config_changed__({'system': {'temperature_unit': unit}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-shutdown-percentage', methods=['POST'])
@cross_origin()
def set_shutdown_percentage():
    percentage = request.json["shutdown-percentage"]
    __on_config_changed__({'system': {'shutdown_percentage': percentage}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-fan-led', methods=['POST'])
@cross_origin()
def set_fan_led():
    led = request.json["led"]
    if led not in ['on', 'off', 'follow']:
        return {"status": False, "error": f"[ERROR] led {led} not found, available values: on, off or follow"}
    __on_config_changed__({'system': {'gpio_fan_led': led}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-fan-mode', methods=['POST'])
@cross_origin()
def set_fan_mode():
    mode = request.json["fan_mode"]
    if not isinstance(mode, int):
        return {"status": False, "error": f"[ERROR] fan mode {mode} not found, available modes: 0, 1, 2, 3, 4, for Alway On, Performance, Cool, Balance, or Silent"}
    if mode < 0 or mode > 4:
        return {"status": False, "error": f"[ERROR] fan mode {mode} not found, available modes: 0, 1, 2, 3, 4, for Alway On, Performance, Cool, Balance, or Silent"}
    __on_config_changed__({'system': {'gpio_fan_mode': mode}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-brightness', methods=['POST'])
@cross_origin()
def set_rgb_brightness():
    brightness = request.json["brightness"]
    __on_config_changed__({'system': {'rgb_brightness': brightness}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-color', methods=['POST'])
@cross_origin()
def set_rgb_color():
    color = request.json["color"]
    __on_config_changed__({'system': {'rgb_color': color}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-enable', methods=['POST'])
@cross_origin()
def set_rgb_enable():
    enable = request.json["enable"]
    __on_config_changed__({'system': {'rgb_enable': enable}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-led-count', methods=['POST'])
@cross_origin()
def set_rgb_led_count():
    led_count = request.json["led_count"]
    if "rgb_led_count_min" in __read_config__()["system"] and led_count < __read_config__()["system"]["rgb_led_count_min"]:
        return {"status": False, "error": f"[ERROR] led count {led_count} not found, available led count: >= {__read_config__()['system']['rgb_led_count_min']}"}
    __on_config_changed__({'system': {'rgb_led_count': led_count}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-style', methods=['POST'])
@cross_origin()
def set_rgb_style():
    style = request.json["style"]
    __on_config_changed__({'system': {'rgb_style': style}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-speed', methods=['POST'])
@cross_origin()
def set_rgb_speed():
    speed = request.json["speed"]
    __on_config_changed__({'system': {'rgb_speed': speed}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-enable', methods=['POST'])
@cross_origin()
def set_rgb_matrix_enable():
    enable = request.json["enable"]
    __on_config_changed__({'system': {'rgb_matrix_enable': enable}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-style', methods=['POST'])
@cross_origin()
def set_rgb_matrix_style():
    style = request.json["style"]
    __on_config_changed__({'system': {'rgb_matrix_style': style}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-color', methods=['POST'])
@cross_origin()
def set_rgb_matrix_color():
    color = request.json["color"]
    __on_config_changed__({'system': {'rgb_matrix_color': color}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-color2', methods=['POST'])
@cross_origin()
def set_rgb_matrix_color2():
    color = request.json["color"]
    __on_config_changed__({'system': {'rgb_matrix_color2': color}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-brightness', methods=['POST'])
@cross_origin()
def set_rgb_matrix_brightness():
    brightness = request.json["brightness"]
    __on_config_changed__({'system': {'rgb_matrix_brightness': brightness}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-rgb-matrix-speed', methods=['POST'])
@cross_origin()
def set_rgb_matrix_speed():
    speed = request.json["speed"]
    __on_config_changed__({'system': {'rgb_matrix_speed': speed}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-debug-level', methods=['POST'])
@cross_origin()
def set_debug_level():
    level = request.json["level"]
    __on_config_changed__({'system': {'debug_level': level}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-oled-sleep-timeout', methods=['POST'])
@cross_origin()
def set_oled_sleep_timeout():
    timeout = request.json["timeout"]
    if not isinstance(timeout, (int, float)) or timeout < 0:
        return {"status": False, "error": f"[ERROR] timeout {timeout} must be a positive number"}
    __on_config_changed__({'system': {'oled_sleep_timeout': timeout}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-oled-enable', methods=['POST'])
@cross_origin()
def set_oled_enable():
    enable = request.json["enable"]
    if not isinstance(enable, bool):
        return {"status": False, "error": f"[ERROR] enable {enable} not found, available values: True or False"}
    __on_config_changed__({'system': {'oled_enable': enable}})
    return {"status": True, "data": "OK"}

# deprecated
@__app__.route(f'{__api_prefix__}/set-oled-disk', methods=['POST'])
@cross_origin()
def set_oled_disk():
    disk = request.json["disk"]
    disks = ["total"]
    disks.extend(get_disks())

    if disk is None:
        disk = "total"
    elif disk not in disks:
        return {"status": False, "error": f"[ERROR] disk {disk} not found, available disks: {disks}"}
    __on_config_changed__({'system': {'oled_disk': disk}})
    return {"status": True, "data": "OK"}

# deprecated
@__app__.route(f'{__api_prefix__}/set-oled-network-interface', methods=['POST'])
@cross_origin()
def set_oled_network_interface():
    interface = request.json["interface"]
    interfaces = ['all']
    interfaces.extend(get_ips().keys())

    if interface is None:
        interface = "eth0"
    elif interface not in interfaces:
        return {"status": False, "error": f"[ERROR] interface {interface} not found, available interfaces: {interfaces}"}
    __on_config_changed__({'system': {'oled_network_interface': interface}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-oled-rotation', methods=['POST'])
@cross_origin()
def set_oled_rotation():
    rotation = request.json["rotation"]
    if rotation not in [0, 180]:
        return {"status": False, "error": f"[ERROR] rotation {rotation} not found, available values: 0 or 180"}
    __on_config_changed__({'system': {'oled_rotation': rotation}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-oled-pages', methods=['POST'])
@cross_origin()
def set_oled_pages():
    pages = request.json["pages"]
    if pages is None:
        return {"status": False, "error": "[ERROR] pages not found"}
    for page in pages:
        if page not in AVAILABLE_OLED_PAGES:
            return {"status": False, "error": f"[ERROR] page {page} not found, available pages: {AVAILABLE_OLED_PAGES}"}
    __on_config_changed__({'system': {'oled_pages': pages}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-send-email-on', methods=['POST'])
@cross_origin()
def set_send_email_on():
    if "on" not in request.json:
        return {"status": False, "error": "[ERROR] on not found"}
    on = request.json["on"]
    if on is None:
        return {"status": False, "error": "[ERROR] on not found"}
    for item in on:
        if item not in AVAILABLE_PIPOWER5_EVENT:
            return {"status": False, "error": f"[ERROR] on {item} not found, available values: {AVAILABLE_PIPOWER5_EVENT}"}
    __on_config_changed__({'system': {'send_email_on': on}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-send-email-to', methods=['POST'])
@cross_origin()
def set_send_email_to():
    if "to" not in request.json:
        return {"status": False, "error": "[ERROR] to not found"}
    to = request.json["to"]
    if to is None:
        return {"status": False, "error": "[ERROR] to not found"}
    __on_config_changed__({'system': {'send_email_to': to}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-smtp-server', methods=['POST'])
@cross_origin()
def set_smtp_server():
    if "server" not in request.json:
        return {"status": False, "error": "[ERROR] server not found"}
    server = request.json["server"]
    if server is None:
        return {"status": False, "error": "[ERROR] server not found"}
    __on_config_changed__({'system': {'smtp_server': server}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-smtp-port', methods=['POST'])
@cross_origin()
def set_smtp_port():
    if "port" not in request.json:
        return {"status": False, "error": "[ERROR] port not found"}
    port = request.json["port"]
    if not isinstance(port, int) or port <= 0:
        return {"status": False, "error": "[ERROR] port must be a positive integer"}
    __on_config_changed__({'system': {'smtp_port': port}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-smtp-email', methods=['POST'])
@cross_origin()
def set_smtp_email():
    if "email" not in request.json:
        return {"status": False, "error": "[ERROR] email not found"}
    email = request.json["email"]
    if email is None:
        return {"status": False, "error": "[ERROR] email not found"}
    __on_config_changed__({'system': {'smtp_email': email}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-smtp-password', methods=['POST'])
@cross_origin()
def set_smtp_password():
    if "password" not in request.json:
        return {"status": False, "error": "[ERROR] password not found"}
    smtp_password = request.json["password"]
    if smtp_password is None:
        return {"status": False, "error": "[ERROR] password not found"}
    if smtp_password == '******':
        return {"status": True, "data": "OK"}
    __on_config_changed__({'system': {'smtp_password': smtp_password}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-smtp-security', methods=['POST'])
@cross_origin()
def set_smtp_security():
    if "security" not in request.json:
        return {"status": False, "error": "[ERROR] security not found"}
    security = request.json["security"]
    if security is None:
        return {"status": False, "error": "[ERROR] security not found"}
    if security not in ['none', 'ssl', 'tls']:
        return {"status": False, "error": "[ERROR] security must be 'none', 'ssl' or 'tls'"}
    __on_config_changed__({'system': {'smtp_security': security}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/test-smtp', methods=['POST', 'GET'])
@cross_origin()
def test_smtp():
    result = __test_smtp__()
    if isinstance(result, (tuple, list)) and len(result) >= 2:
        status, error = result[0], result[1]
    elif result:
        status, error = True, ""
    else:
        status, error = False, "SMTP test failed"
    if status:
        return {"status": status, "data": "OK"}
    else:
        return {"status": status, "error": f'{error}'}

@__app__.route(f'{__api_prefix__}/set-pipower5-buzz-on', methods=['POST'])
@cross_origin()
def set_pipower5_buzz_on():
    if "on" not in request.json:
        return {"status": False, "error": "[ERROR] on not found"}
    on = request.json["on"]
    if on is None:
        return {"status": False, "error": "[ERROR] on not found"}
    for item in on:
        if item not in AVAILABLE_PIPOWER5_EVENT:
            return {"status": False, "error": f"[ERROR] on {item} not found, available values: {AVAILABLE_PIPOWER5_EVENT}"}
    __on_config_changed__({'system': {'pipower5_buzz_on': on}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-pipower5-buzzer-volume', methods=['POST'])
@cross_origin()
def set_pipower5_buzzer_volume():
    if "volume" not in request.json:
        return {"status": False, "error": "[ERROR] volume not found"}
    volume = request.json["volume"]
    if volume is None:
        return {"status": False, "error": "[ERROR] volume not found"}
    if volume < 0 or volume > 10:
        return {"status": False, "error": "[ERROR] volume must be between 0 and 100"}
    __on_config_changed__({'system': {'pipower5_buzzer_volume': volume}})
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/play-pipower5-buzzer', methods=['POST'])
@cross_origin()
def play_pipower5_buzzer():
    if "event" not in request.json:
        return {"status": False, "error": "[ERROR] event not found"}
    event = request.json["event"]
    if event is None:
        return {"status": False, "error": "[ERROR] event not found"}
    if event not in AVAILABLE_PIPOWER5_EVENT:
        return {"status": False, "error": f"[ERROR] event {event} not found, available values: {AVAILABLE_PIPOWER5_EVENT}"}
    __play_pipower5_buzzer__(event)
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/clear-history', methods=['POST', 'GET'])
@cross_origin()
def clear_history():
    if __enable_history__ == False:
        return {"status": False, "error": "History is not enabled"}
    __db__.clear_measurement('history')
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/delete-log-file', methods=['POST'])
@cross_origin()
def delete_log_file():
    filename = request.json["filename"]
    file_path = _safe_log_file(filename) if filename is not None else None
    if file_path is None or path.exists(file_path) == False:
        return {"status": False, "error": f"[ERROR] file {filename} not found"}
    try:
        remove(file_path)
        return {"status": True, "data": "OK"}
    except Exception as e:
        return {"status": False, "error": str(e)}

@__app__.route(f'{__api_prefix__}/start-ups-power-failure-simulation', methods=['POST', 'GET'])
@cross_origin()
def set_ups_vbus_enable():
    import subprocess
    time = request.json["time"]
    print(f"start-ups-blackout-simulation {time}")
    subprocess.Popen(['sudo', 'pipower5', '--power-failure-simulation', f'{time}'])
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/get-ups-power-failure-simulation', methods=['POST', 'GET'])
@cross_origin()
def get_ups_blackout_simulation():
    import json
    import os
    import time

    try:
        timeout = request.json["timeout"]
    except:
        timeout = 3
    
    st = time.time()
    file_path = '/opt/pipower5/blackout_simulation'
    while os.path.exists(file_path + ".lock") and time.time() - st < timeout:
        print("file is being written ...")
        time.sleep(1)
    with open(file_path + '.json', 'r', encoding='utf-8') as f:
        data = json.load(f)
    return {"status": True, "data":data}

@__app__.route(f'{__api_prefix__}/set-restart-service', methods=['POST'])
@cross_origin()
def set_restart_service():
    __restart_service__()
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-shutdown', methods=['POST'])
@cross_origin()
def set_shutdown():
    __log__.info("Shutdown requested")
    __shutdown__()
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-reboot', methods=['POST'])
@cross_origin()
def set_reboot():
    __log__.info("Reboot requested")
    __reboot__()
    return {"status": True, "data": "OK"}

@__app__.route(f'{__api_prefix__}/set-database-retention-days', methods=['POST'])
@cross_origin()
def set_database_retention_days():
    database_retention_days = request.json["days"]
    if database_retention_days is None:
        return {"status": False, "error": "[ERROR] database_retention_days not found"}
    __on_config_changed__({'system': {'database_retention_days': database_retention_days}})
    return {"status": True, "data": "OK"}

# Catch-all route for single-page application
@__app__.route(f'{__api_prefix__}/get-ips')
@cross_origin()
def get_ips_endpoint():
    data = __get_ip_data__()
    if not data or not data.get('ips'):
        # Fallback: extract IP keys from cached data (old pm_auto)
        raw = __read_data__()
        ip_keys = ['ips', 'network_type'] + [k for k in raw if k.startswith('ip_') or k.startswith('mac_')]
        data = {k: raw[k] for k in ip_keys if k in raw}
    return {"status": True, "data": data}

@__app__.route('/<path:path>')
@cross_origin()
def catch_all(path):
    with open(f'{__app__.static_folder}/index.html') as f:
        return f.read()

class PMDashboard():
    def __init__(self, device_info=None, database='pm_dashboard', config=None, log=None, get_logger=None):
        global __config__
        global __device_info__, __log_path__, __enable_history__
        global __data_logger__, __db__, __log__, __restart_service__
        global AVAILABLE_OLED_PAGES

        __device_info__ = device_info
        if 'app_name' in __device_info__:
            app_name = __device_info__['app_name']
        else:
            app_name = __device_info__['id']
        __log_path__ = f'/var/log/{app_name}'

        if get_logger:
            self.log = get_logger(__name__)
        else:
            self.log = log or logging.getLogger(__name__)
        __log__ = self.log

        __config__ = config
        if __config__['system'].get('cors_origins'):
            origins = __config__['system']['cors_origins']
            if isinstance(origins, str):
                origins = [o.strip() for o in origins.split(',') if o.strip()]
            __app__.config['CORS_ORIGINS'] = origins

        if 'enable_history' not in __config__['system']:
            __config__['system']['enable_history'] = False
        if 'virtual_interface_prefixes' not in __config__['system']:
            __config__['system']['virtual_interface_prefixes'] = list(DEFAULT_VIRTUAL_INTERFACE_PREFIXES)
        __enable_history__ = __config__['system']['enable_history']
        if 'database_retention_days' not in __config__['system']:
            __config__['system']['database_retention_days'] = 30
        database_retention_days = __config__['system']['database_retention_days']

        if __enable_history__:
            __db__ = Database(database, log=log, retention_days=database_retention_days)
        self.data_logger = DataLogger(
            database=__db__,
            interval=__config__['system']['data_interval'],
            log=self.log)
        __data_logger__ = self.data_logger
        self.data_logger.set_virtual_interface_prefixes(__config__['system']['virtual_interface_prefixes'])
        if __db__ is not None:
            __db__.set_virtual_prefixes(__config__['system']['virtual_interface_prefixes'])

        self.started = False

        AVAILABLE_OLED_PAGES = []
        for item in __device_info__['peripherals']:
            if item.startswith("oled_page_"):
                AVAILABLE_OLED_PAGES.append(item.split("oled_page_")[1])

    @log_error
    def set_debug_level(self, level):
        self.log.setLevel(level)
    
    @log_error
    def set_test_smtp(self, func):
        global __test_smtp__
        __test_smtp__ = func

    @log_error
    def start(self):
        self.log.debug("Initializing Dashboard Server")
        self.log.info(f"Starting Dashboard Server on {__host__}:{__port__}")
        self.server = make_server(__host__, __port__, __app__)
        self.ctx = __app__.app_context()
        self.ctx.push()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.log.info("Dashboard Server Started")

    @log_error
    def update_config(self, config):
        patch = {}
        if 'data_interval' in config:
            self.data_logger.set_interval(config['data_interval'])
            patch['data_interval'] = config['data_interval']
        if 'database_retention_days' in config:
            if __db__ is not None:
                __db__.set_retention_days(config['database_retention_days'])
                patch['database_retention_days'] = config['database_retention_days']
        if 'virtual_interface_prefixes' in config:
            prefixes = config['virtual_interface_prefixes']
            if isinstance(prefixes, list) and all(isinstance(prefix, str) for prefix in prefixes):
                self.data_logger.set_virtual_interface_prefixes(prefixes)
                if __db__ is not None:
                    __db__.set_virtual_prefixes(prefixes)
                patch['virtual_interface_prefixes'] = prefixes
        return patch

    @log_error
    def set_read_data(self, func):
        global __read_data__
        __read_data__ = func
        self.data_logger.set_read_data(func)

    @log_error
    def set_get_ip_data(self, func):
        global __get_ip_data__
        __get_ip_data__ = func

    @log_error
    def set_read_config(self, func):
        global __read_config__
        __read_config__ = func

    @log_error
    def set_on_config_changed(self, func):
        global __on_config_changed__
        __on_config_changed__ = func

    @log_error
    def set_on_restart_service(self, func):
        global __restart_service__
        __restart_service__ = func

    @log_error
    def set_play_pipower5_buzzer(self, func):
        global __play_pipower5_buzzer__
        __play_pipower5_buzzer__ = func

    @log_error
    def run(self):
        self.started = True
        if __enable_history__:
            self.log.debug("Starting Database")
            __db__.start()
            self.log.info("Database Started")
        self.log.debug("Starting Data Logger")
        self.data_logger.start()
        self.log.info("Data Logger Started")
        self.server.serve_forever()
        self.log.info("Dashboard Server started")

    @log_error
    def shutdown(self):
        self.server.shutdown()

    @log_error
    def stop(self):
        self.log.debug("Stopping Dashboard Server")
        if self.started:
            self.data_logger.stop()
            if __db__:
                __db__.close()
            self.server.shutdown()
            self.server.server_close()
            self.started = False
            self.thread.join(timeout=5)
            self.log.info("Dashboard Server stopped")

