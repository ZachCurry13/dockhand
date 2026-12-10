"""The summary shown before installing."""
from . import ask


def summary(app, spec, values):
    ask.say(f"\n=== {app} ===")
    ask.say(f"Image     {spec['repository']}:{spec['tag']}")
    for p in values["ports"]:
        ask.say(f"Port      NAS {p['port_number']} -> container {p['container_port']}/{p['protocol']}")
    for s in values["storage"]:
        if s["type"] == "tmpfs":
            ask.say(f"RAM dir   {s['mount_path']} (up to {s['tmpfs_config']['size']} MiB, emptied on restart)")
            continue
        where = (s["host_path_config"]["path"] if s["type"] == "host_path"
                 else f"ixVolume {s['ix_volume_config']['dataset_name']}")
        ask.say(f"Folder    {where} -> {s['mount_path']}{' (read-only)' if s['read_only'] else ''}")
    for e in values["envs"]:
        shown = "(hidden)" if ask.looks_secret(e["name"]) and e["value"] else e["value"]
        ask.say(f"Env       {e['name']}={shown}")
    who = f"{values['run_as']['user']}:{values['run_as']['group']}"
    if not values["run_as_custom_user"]:
        who = f"set by the image from PUID/PGID ({who})"
    ask.say(f"User      {who}   Restart: unless stopped")
    lim = values["resources"].get("limits")
    gpu = "   GPU: Intel/AMD passed through" if values["resources"]["gpus"]["use_all_gpus"] else ""
    ask.say("Limits    " + (f"{lim['cpus']} CPUs, {lim['memory']} MB RAM" if lim else "none") + gpu)
