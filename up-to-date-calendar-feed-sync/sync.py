import base64
import hashlib
import html
import io
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path("/data")
CONFIG = DATA / "calendars.json"
STATE = DATA / "state.json"
PASSWORD = DATA / "radicale-password"
DEFAULT_CONFIG = {
    "interval_hours": 6,
    "server": "http://radicale:5232",
    "username": "radicale",
    "calendars": [{
        "name": "Lives Twitch ARTE",
        "source": "https://nextlive.arte.tv/api/ics/all",
        "collection": "arte-nextlive",
        "enabled": True,
        "adopt_existing": True,
    }],
}
LOG = logging.getLogger("calendar-feed-sync")
STATUS = {"message": "En attente de la première synchronisation"}
DAV = "{DAV:}"
CAL = "{urn:ietf:params:xml:ns:caldav}"


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    os.replace(temporary, path)


def read_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


HTTP = urllib.request.build_opener(NoRedirect)


def request(method, url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with HTTP.open(req, timeout=40) as response:
            body = response.read(10_000_001)
            if len(body) > 10_000_000:
                raise ValueError("Réponse trop volumineuse")
            return response.status, response.headers, body
    except urllib.error.HTTPError as error:
        return error.code, error.headers, b""


def require_status(status, expected):
    if status not in expected:
        raise RuntimeError(f"Réponse HTTP {status}")


def unfold(lines):
    result = []
    for line in lines:
        if line.startswith((" ", "\t")) and result:
            result[-1] += line[1:]
        else:
            result.append(line)
    return result


def event_uid(lines):
    depth = 0
    values = []
    for line in unfold(lines):
        if line.startswith("BEGIN:"):
            depth += 1
        elif line.startswith("END:"):
            depth -= 1
        elif depth == 1 and line.startswith("UID:"):
            values.append(line[4:])
    if len(values) != 1 or not values[0]:
        raise ValueError("Événement sans UID unique")
    return values[0]


def parse_calendar(data):
    lines = data.decode("utf-8-sig").splitlines()
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        raise ValueError("Flux ICS invalide")
    stack, zones, events = [], [], {}
    component = []
    for line in lines:
        if line.startswith("BEGIN:"):
            name = line[6:]
            if len(stack) == 1:
                component = []
            stack.append(name)
        if len(stack) >= 2:
            component.append(line)
        if line.startswith("END:"):
            if not stack or stack[-1] != line[4:]:
                raise ValueError("Composants ICS incohérents")
            stack.pop()
            if len(stack) == 1:
                if component[0] == "BEGIN:VTIMEZONE":
                    zones.append(component)
                elif component[0] == "BEGIN:VEVENT":
                    events.setdefault(event_uid(component), []).append(component)
                else:
                    raise ValueError("Type de composant ICS non pris en charge")
    if stack or not events:
        raise ValueError("Flux vide ou incomplet, synchronisation suspendue")
    result = {}
    for uid, instances in events.items():
        content = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Calendar Feed Sync//EN"]
        for zone in zones:
            content.extend(zone)
        for instance in instances:
            content.extend(instance)
        content.append("END:VCALENDAR")
        result[uid] = ("\r\n".join(content) + "\r\n").encode()
    return result


def validate_config(config):
    interval = config["interval_hours"]
    if not isinstance(interval, (int, float)) or interval < 0.1:
        raise ValueError("Intervalle invalide")
    server = urllib.parse.urlsplit(config["server"])
    if server.scheme not in ("http", "https") or not server.netloc or server.query or server.fragment:
        raise ValueError("Adresse CalDAV invalide")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", config["username"]):
        raise ValueError("Utilisateur CalDAV invalide")
    collections = set()
    for calendar in config["calendars"]:
        slug = calendar["collection"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,63}", slug) or slug in collections:
            raise ValueError("Collection invalide ou dupliquée")
        collections.add(slug)
        source = urllib.parse.urlsplit(calendar["source"])
        if source.scheme != "https" or not source.netloc or not calendar["name"]:
            raise ValueError("Source ou nom invalide")


def collection_url(config, calendar):
    return (config["server"].rstrip("/") + "/" + config["username"] + "/"
            + calendar["collection"] + "/")


def calendar_exists(url, auth):
    status, _, body = request("PROPFIND", url, b'<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>',
                              {**auth, "Depth": "0", "Content-Type": "application/xml"})
    if status == 404:
        return None
    require_status(status, (207,))
    root = ET.fromstring(body)
    if root.find(".//" + CAL + "calendar") is None:
        raise ValueError("La destination existe mais n’est pas un calendrier")
    return root.findtext(".//" + DAV + "displayname")


def create_collection(url, name, auth):
    root = ET.Element(CAL + "mkcalendar")
    prop = ET.SubElement(ET.SubElement(root, DAV + "set"), DAV + "prop")
    ET.SubElement(prop, DAV + "displayname").text = name
    components = ET.SubElement(prop, CAL + "supported-calendar-component-set")
    ET.SubElement(components, CAL + "comp", {"name": "VEVENT"})
    status, _, _ = request("MKCALENDAR", url, ET.tostring(root, encoding="utf-8"),
                           {**auth, "Content-Type": "application/xml"})
    require_status(status, (201,))


def rename_collection(url, name, auth):
    root = ET.Element(DAV + "propertyupdate")
    prop = ET.SubElement(ET.SubElement(root, DAV + "set"), DAV + "prop")
    ET.SubElement(prop, DAV + "displayname").text = name
    status, _, body = request("PROPPATCH", url, ET.tostring(root, encoding="utf-8"),
                              {**auth, "Content-Type": "application/xml"})
    require_status(status, (207,))
    if calendar_exists(url, auth) != name:
        raise ValueError("Renommage de la collection refusé")


def resource_name(uid):
    return hashlib.sha256(uid.encode()).hexdigest() + ".ics"


def sync_calendar(config, calendar, state, auth):
    status, _, body = request("GET", calendar["source"])
    require_status(status, (200,))
    events = parse_calendar(body)
    url = collection_url(config, calendar)
    key = config["server"].rstrip("/") + "/" + config["username"] + "/" + calendar["collection"]
    records = state.get(key, {})
    existing_name = calendar_exists(url, auth)
    if existing_name is None:
        if records:
            raise ValueError("Collection précédemment synchronisée introuvable")
        create_collection(url, calendar["name"], auth)
    elif existing_name != calendar["name"]:
        if key not in state:
            raise ValueError("Le nom de la collection existante diffère")
        rename_collection(url, calendar["name"], auth)
    elif key not in state and not calendar.get("adopt_existing", False):
        raise ValueError("Collection existante, adoption explicite requise")
    state[key] = records
    write_json(STATE, state)
    added = updated = removed = conflicts = 0
    for uid, payload in events.items():
        resource = url + resource_name(uid)
        digest = hashlib.sha256(payload).hexdigest()
        record = records.get(uid)
        status, headers, remote = request("GET", resource, headers=auth)
        require_status(status, (200, 404))
        etag = headers.get("ETag")
        if status == 200:
            if event_uid_from_calendar(remote) != uid or not etag:
                conflicts += 1
                continue
            if record and record["etag"] != etag:
                conflicts += 1
                continue
            if not record and not calendar.get("adopt_existing", False):
                conflicts += 1
                continue
            if record and record["digest"] == digest:
                record["missing"] = 0
                continue
            condition = {"If-Match": etag}
        else:
            if record:
                conflicts += 1
                continue
            condition = {"If-None-Match": "*"}
        status, _, _ = request("PUT", resource, payload,
                               {**auth, **condition, "Content-Type": "text/calendar; charset=utf-8"})
        require_status(status, (201, 204))
        status, headers, _ = request("GET", resource, headers=auth)
        require_status(status, (200,))
        etag = headers.get("ETag")
        if not etag:
            raise ValueError("ETag absent après écriture")
        records[uid] = {"digest": digest, "etag": etag, "missing": 0}
        write_json(STATE, state)
        if condition.get("If-Match"):
            updated += 1
        else:
            added += 1
    missing_count = sum(uid not in events for uid in records)
    if missing_count > max(10, len(records) // 2):
        write_json(STATE, state)
        return f"{calendar['name']} : {added} ajout(s), {updated} mise(s) à jour, suppression massive suspendue, {conflicts} conflit(s)"
    for uid in list(records):
        if uid in events:
            continue
        record = records[uid]
        record["missing"] += 1
        if record["missing"] < 2:
            continue
        status, _, _ = request("DELETE", url + resource_name(uid),
                               headers={**auth, "If-Match": record["etag"]})
        if status in (200, 204, 404):
            del records[uid]
            removed += 1
        elif status == 412:
            conflicts += 1
        else:
            require_status(status, (200, 204, 404))
    write_json(STATE, state)
    return f"{calendar['name']} : {added} ajout(s), {updated} mise(s) à jour, {removed} retrait(s), {conflicts} conflit(s)"


def event_uid_from_calendar(data):
    lines = unfold(data.decode("utf-8-sig").splitlines())
    values = [line[4:] for line in lines if line.startswith("UID:")]
    return values[0] if values and len(set(values)) == 1 else None


def credentials_for(config):
    password = os.environ.get("RADICALE_PASSWORD", "")
    if not password and PASSWORD.exists():
        password = PASSWORD.read_text().rstrip("\r\n")
    if not password:
        raise ValueError("Configure le mot de passe Radicale dans les réglages de l’app")
    credentials = (config["username"] + ":" + password).encode()
    return {"Authorization": "Basic " + base64.b64encode(credentials).decode()}


def export_backup():
    destination = os.environ.get("BACKUP_EXPORT_DIR")
    if not destination:
        return
    config = read_json(CONFIG, DEFAULT_CONFIG)
    validate_config(config)
    auth = credentials_for(config)
    principal = config["server"].rstrip("/") + "/" + config["username"] + "/"
    status, _, listing = request("PROPFIND", principal,
        b'<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>',
        {**auth, "Depth": "1", "Content-Type": "application/xml"})
    require_status(status, (207,))
    root = ET.fromstring(listing)
    collections = []
    for response in root.findall(DAV + "response"):
        types = response.find(".//" + DAV + "resourcetype")
        if types is None:
            continue
        if types.find(CAL + "calendar") is not None:
            extension = "ics"
        elif types.find("{urn:ietf:params:xml:ns:carddav}addressbook") is not None:
            extension = "vcf"
        else:
            continue
        href = response.findtext(DAV + "href")
        if not href:
            raise ValueError("Collection sans adresse")
        url = urllib.parse.urljoin(principal, href)
        if not url.startswith(principal) or url == principal:
            raise ValueError("Collection hors du compte")
        name = response.findtext(".//" + DAV + "displayname") or href
        collections.append((url, name, extension))
    if not collections:
        raise ValueError("Aucune collection à exporter")
    files = {"calendars.json": json.dumps(config, indent=2, ensure_ascii=False).encode()}
    manifest = []
    for url, name, extension in sorted(collections):
        status, _, content = request("GET", url, headers=auth)
        require_status(status, (200,))
        marker = b"BEGIN:VCALENDAR" if extension == "ics" else b"BEGIN:VCARD"
        if marker not in content and not (extension == "vcf" and not content.strip()):
            raise ValueError("Export de collection vide ou invalide")
        filename = hashlib.sha256(url.encode()).hexdigest()[:20] + "." + extension
        files[filename] = content
        manifest.append({"name": name, "collection": urllib.parse.urlsplit(url).path, "file": filename})
    files["manifest.json"] = json.dumps(manifest, indent=2, ensure_ascii=False).encode()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        for filename, content in sorted(files.items()):
            info = zipfile.ZipInfo(filename)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            output.writestr(info, content)
    target = Path(destination) / "calendar-export.zip"
    data = archive.getvalue()
    if target.exists() and target.read_bytes() == data:
        LOG.info("Export de sauvegarde inchangé (%d collections)", len(collections))
        return
    temporary = target.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    os.replace(temporary, target)
    LOG.info("Export de sauvegarde enregistré (%d collections)", len(collections))


def sync_all():
    config = read_json(CONFIG, DEFAULT_CONFIG)
    validate_config(config)
    auth = credentials_for(config)
    state = read_json(STATE, {})
    messages = []
    for calendar in config["calendars"]:
        if not calendar.get("enabled", True):
            continue
        try:
            messages.append(sync_calendar(config, calendar, state, auth))
        except Exception as error:
            detail = str(error) if isinstance(error, ValueError) else type(error).__name__
            messages.append(f"{calendar['name']} : échec ({detail})")
    return messages


class StatusHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("<!doctype html><html lang='fr'><meta charset='utf-8'>"
                "<title>Calendar Feed Sync</title><h1>Calendar Feed Sync</h1><p>"
                + html.escape(STATUS["message"]) + "</p>"
                "<p>La configuration se trouve dans calendars.json dans les données de l’app.</p></html>").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    DATA.mkdir(parents=True, exist_ok=True)
    if not CONFIG.exists():
        write_json(CONFIG, DEFAULT_CONFIG)
    server = ThreadingHTTPServer(("0.0.0.0", 8080), StatusHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        interval = 6
        try:
            messages = sync_all()
            interval = read_json(CONFIG, DEFAULT_CONFIG)["interval_hours"]
            STATUS["message"] = " | ".join(messages) or "Aucun abonnement actif"
        except Exception as error:
            STATUS["message"] = str(error) if isinstance(error, ValueError) else type(error).__name__
        try:
            export_backup()
        except Exception as error:
            LOG.error("Export de sauvegarde en échec (%s)", type(error).__name__)
        LOG.info("%s", STATUS["message"])
        time.sleep(interval * 3600)


if __name__ == "__main__":
    main()
