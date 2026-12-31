from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from netbox_unifi_sync.services import sync_engine
from netbox_unifi_sync.services.sync import client_devices


def test_eligible_clients_supports_both_apis_and_excludes_vms_and_vpns():
    clients = [
        {"macAddress": "10:22:33:44:55:66", "name": "Laptop", "type": "WIRELESS"},
        {"mac": "102233445566", "hostname": "Duplicate"},
        {"mac": "20-22-33-44-55-66", "hostname": "Printer", "last_seen": 99999},
        {"mac": "BC:24:11:00:00:01", "name": "VM"},
        {"mac": "52:54:00:00:00:01", "name": "QEMU"},
        {"mac": "30:22:33:44:55:66", "type": "VPN"},
        {"mac": "40:22:33:44:55:66", "name": "Managed switch"},
        {"mac": "50:22:33:44:55:66", "last_seen": 1},
        {"mac": "ff:ff:ff:ff:ff:ff"},
        {"mac": "not-a-mac"},
    ]
    managed = [{"macAddress": "40:22:33:44:55:66"}]
    assert list(client_devices.eligible_clients(clients, managed, now=100000)) == [
        ("10:22:33:44:55:66", "Laptop"),
        ("20:22:33:44:55:66", "Printer"),
    ]


def test_import_is_idempotent_and_creates_one_interface(monkeypatch):
    nb = Mock()
    nb.dcim.devices.get.return_value = None
    nb.dcim.devices.filter.return_value = []
    nb.dcim.manufacturers.get.return_value = SimpleNamespace(id=1)
    nb.dcim.device_types.get.return_value = SimpleNamespace(id=2)
    nb.dcim.device_roles.get.return_value = SimpleNamespace(id=3)
    nb.dcim.devices.create.return_value = SimpleNamespace(id=4)
    nb.dcim.interfaces.create.return_value = SimpleNamespace(id=5)
    monkeypatch.setattr(client_devices, "_site_transaction", lambda _: nullcontext())
    monkeypatch.setattr(client_devices, "_mac_exists", lambda _: False)
    assign = Mock()
    monkeypatch.setattr(client_devices, "_assign_mac", assign)
    monkeypatch.setenv("NETBOX_DEVICE_STATUS", "active")
    site = SimpleNamespace(id=6, name="Example")
    tenant = SimpleNamespace(id=7)
    mac = "10:22:33:44:55:66"

    assert client_devices._import_client(nb, site, tenant, mac, "Printer")
    nb.dcim.devices.create.assert_called_once_with({
        "name": "Printer", "serial": "unifi-client:" + mac,
        "site": 6, "tenant": 7, "device_type": 2, "role": 3, "status": "active",
    })
    nb.dcim.interfaces.create.assert_called_once_with({
        "device": 4, "name": "Network", "type": "other", "enabled": True,
    })
    assign.assert_called_once_with(nb.dcim.interfaces.create.return_value, mac)
    nb.dcim.devices.get.return_value = nb.dcim.devices.create.return_value

    assert not client_devices._import_client(nb, site, tenant, mac, "Renamed")
    assert nb.dcim.devices.create.call_count == 1


def test_existing_mac_or_same_name_is_not_overwritten(monkeypatch):
    nb = Mock()
    nb.dcim.devices.get.return_value = None
    site = SimpleNamespace(id=1, name="Example")
    tenant = SimpleNamespace(id=2)
    monkeypatch.setattr(client_devices, "_site_transaction", lambda _: nullcontext())
    monkeypatch.setattr(client_devices, "_mac_exists", lambda _: True)
    assert not client_devices._import_client(nb, site, tenant, "10:22:33:44:55:66", "Client")
    monkeypatch.setattr(client_devices, "_mac_exists", lambda _: False)
    nb.dcim.devices.filter.return_value = [SimpleNamespace(id=3)]
    assert not client_devices._import_client(nb, site, tenant, "10:22:33:44:55:66", "Client")
    nb.dcim.devices.create.assert_not_called()


def test_client_sync_toggles_devices_before_ips(monkeypatch):
    calls = []
    monkeypatch.setattr(sync_engine, "sync_client_devices", lambda *args: calls.append("devices"))
    monkeypatch.setattr(sync_engine, "sync_client_ips", lambda *args: calls.append("ips"))
    monkeypatch.setenv("SYNC_CLIENT_DEVICES", "false")
    monkeypatch.setenv("SYNC_CLIENT_IPS", "true")
    sync_engine.sync_site_clients(None, None, None, None)
    assert calls == ["ips"]
    calls.clear()
    monkeypatch.setenv("SYNC_CLIENT_DEVICES", "true")
    sync_engine.sync_site_clients(None, None, None, None)
    assert calls == ["devices", "ips"]


def test_client_device_excluded_from_stale_cleanup(monkeypatch):
    nb = Mock()
    device = Mock(serial="unifi-client:10:22:33:44:55:66")
    nb.dcim.devices.filter.return_value = [device]
    monkeypatch.setattr(sync_engine, "_cleanup_stale_days", lambda: 0)
    assert sync_engine.cleanup_stale_devices(
        nb, SimpleNamespace(id=1, name="Example"), SimpleNamespace(id=2), set()
    ) == 0
    device.delete.assert_not_called()


def test_client_inventory_does_not_take_over_existing_ip(monkeypatch):
    monkeypatch.setenv("SYNC_CLIENT_DEVICES", "true")
    monkeypatch.setenv("SYNC_CLIENT_IPS", "true")
    monkeypatch.setenv("SYNC_STALE_CLEANUP", "false")
    nb = Mock()
    nb.ipam.prefixes.filter.return_value = [SimpleNamespace(prefix="192.0.2.0/24")]
    ip = Mock(tags=[SimpleNamespace(id=12)], assigned_object_id=9,
              assigned_object_type="dcim.interface")
    nb.ipam.ip_addresses.get.return_value = ip
    monkeypatch.setattr(sync_engine, "ensure_tag", lambda *args, **kwargs: SimpleNamespace(id=12))
    monkeypatch.setattr(sync_engine, "_lookup_interface_by_mac", lambda *args: SimpleNamespace(id=10))
    site_obj = Mock()
    site_obj.client.all.return_value = [{"macAddress": "10:22:33:44:55:66", "ipAddress": "192.0.2.10"}]
    sync_engine.sync_client_ips(nb, site_obj, SimpleNamespace(name="Example", id=1), SimpleNamespace(id=2))
    ip.save.assert_not_called()
    assert ip.assigned_object_id == 9
