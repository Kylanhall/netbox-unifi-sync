"""Opt-in, non-destructive inventory of connected UniFi clients."""

import logging
import os
import re
import time
from contextlib import contextmanager

logger = logging.getLogger(__name__)

SERIAL_PREFIX = "unifi-client:"
# Known virtualization OUIs; absence from this list is not proof of physical hardware.
VM_PREFIXES = ("525400", "BC2411", "000C29", "005056", "000569", "001C14", "00155D", "080027")


def normalize_client_mac(value):
    raw = re.sub(r"[:.\-]", "", str(value or "").strip()).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", raw):
        return None
    if int(raw[:2], 16) & 1 or raw == "000000000000":
        return None
    return ":".join(raw[i:i + 2] for i in range(0, 12, 2))


def is_client_serial(serial):
    return str(serial or "").lower().startswith(SERIAL_PREFIX)


def eligible_clients(clients, managed_devices=(), now=None):
    """Yield unique, recently seen clients, excluding VPNs and common VM MACs."""
    now = time.time() if now is None else now
    managed = {
        normalize_client_mac(d.get("mac") or d.get("macAddress"))
        for d in managed_devices
    }
    seen = set()
    for client in clients:
        mac = normalize_client_mac(client.get("mac") or client.get("macAddress"))
        if not mac or mac in managed or mac in seen:
            continue
        kind = str(client.get("type") or "").lower()
        if "vpn" in kind or mac.replace(":", "").startswith(VM_PREFIXES):
            continue
        try:
            if now - float(client.get("last_seen") or client.get("lastSeen") or now) > 86400:
                continue
        except (TypeError, ValueError):
            pass  # Integration API returns connected clients and ISO timestamps.
        name = str(client.get("name") or client.get("hostname") or client.get("display_name") or mac)
        name = " ".join(name.split())[:64] or mac
        seen.add(mac)
        yield mac, name


@contextmanager
def _site_transaction(site_id):
    from dcim.models import Site
    from django.db import transaction

    # Serialize competing client imports at the same site and roll back partial devices.
    with transaction.atomic():
        Site.objects.select_for_update().get(pk=site_id)
        yield


def _mac_exists(mac):
    """Fail closed on database errors; honor existing physical and VM interfaces."""
    try:
        from dcim.models import MACAddress
    except ImportError:  # NetBox before 4.5
        from dcim.models import Interface
        from virtualization.models import VMInterface
        return (Interface.objects.filter(mac_address=mac).exists()
                or VMInterface.objects.filter(mac_address=mac).exists())
    return MACAddress.objects.filter(mac_address=mac).exists()


def _assign_mac(interface, mac):
    try:
        from dcim.models import MACAddress, Interface
    except ImportError:  # NetBox before 4.5
        interface.mac_address = mac
        interface.save()
        return

    from django.contrib.contenttypes.models import ContentType

    mac_record, _ = MACAddress.objects.get_or_create(
        mac_address=mac,
        assigned_object_type=ContentType.objects.get_for_model(Interface),
        assigned_object_id=interface.id,
    )
    raw = Interface.objects.get(pk=interface.id)
    raw.primary_mac_address = mac_record
    raw.save()


def _get_or_create(endpoint, lookup, payload):
    existing = endpoint.get(**lookup)
    if existing:
        return existing
    try:
        return endpoint.create(payload)
    except RuntimeError:
        # The ORM adapter contains constraint errors in a savepoint.
        existing = endpoint.get(**lookup)
        if existing:
            return existing
        raise


def _import_client(nb, site, tenant, mac, name):
    serial = SERIAL_PREFIX + mac
    with _site_transaction(site.id):
        # Never infer ownership from the name, and never replace a curated device.
        if nb.dcim.devices.get(site_id=site.id, serial=serial) or _mac_exists(mac):
            return False
        if nb.dcim.devices.filter(site_id=site.id, name__iexact=name):
            logger.info("Client name already exists at site %s; skipping %s", site.name, name)
            return False

        manufacturer = _get_or_create(
            nb.dcim.manufacturers, {"slug": "unifi-discovered-client"},
            {"name": "Unknown Client", "slug": "unifi-discovered-client"},
        )
        device_type = _get_or_create(
            nb.dcim.device_types,
            {"manufacturer_id": manufacturer.id, "slug": "unclassified-client"},
            {"manufacturer": manufacturer.id, "model": "Unclassified Client",
             "slug": "unclassified-client", "u_height": 0, "is_full_depth": False},
        )
        role = _get_or_create(
            nb.dcim.device_roles, {"slug": "network-client"},
            {"name": "Network Client", "slug": "network-client", "color": "607d8b"},
        )
        device = nb.dcim.devices.create({
            "name": name, "serial": serial, "site": site.id, "tenant": tenant.id,
            "device_type": device_type.id, "role": role.id,
            "status": os.getenv("NETBOX_DEVICE_STATUS") or "planned",
        })
        interface = nb.dcim.interfaces.create({
            "device": device.id, "name": "Network", "type": "other", "enabled": True,
        })
        _assign_mac(interface, mac)
        return True


def sync_client_devices(nb, site_obj, nb_site, tenant, managed_devices=()):
    """Import new client devices only; existing hardware and VMs are untouched."""
    clients = site_obj.client.all()
    # Device inventory can be disabled independently: still exclude managed UniFi MACs.
    if not managed_devices:
        managed_devices = site_obj.device.all()
    imported = 0
    for mac, name in eligible_clients(clients, managed_devices):
        try:
            imported += int(_import_client(nb, nb_site, tenant, mac, name))
        except Exception as exc:
            logger.warning("Could not import client %s at site %s: %s", mac, nb_site.name, exc)
    logger.info("Imported %d client device(s) at site %s", imported, nb_site.name)
    return imported
