"""The deployment: which robots exist, their domains, the sensors installed in each
robot's cell, and link timing. Both the orchestrator and the executor read it
(scenarios/site.toml). It holds no world state and no fault.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .catalog import Catalog
from .protocol import ticks


class SiteError(Exception):
    pass


@dataclass(frozen=True)
class RobotSite:
    id: str
    domain: str
    sensors: tuple[str, ...]  # sensor types installed in this robot's cell


@dataclass(frozen=True)
class Site:
    robots: dict[str, RobotSite]  # by robot id, in file order
    latency_ticks: int  # one-way message delay
    heartbeat_ticks: int  # robots send a heartbeat this often
    missed_beats: int  # the orchestrator declares a link down after this many missed heartbeats

    def sensor_id(self, robot: str, kind: str) -> str:
        return f"{robot}.{kind}"


def load_site(path: Path | str, catalog: Catalog) -> Site:
    path = Path(path)
    try:
        with path.open("rb") as handle:
            body = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SiteError(f"{path.name}: {exc}") from exc

    link = body.get("link", {})
    robots = {}
    domains_seen = set()
    for robot_id, entry in body.get("robots", {}).items():
        domain = entry.get("domain")
        sensors = tuple(entry.get("sensors", ()))
        if domain not in catalog.worlds:
            raise SiteError(f"{path.name}: robot {robot_id} has unknown domain {domain!r}")
        if domain in domains_seen:
            raise SiteError(f"{path.name}: more than one robot in domain {domain!r}")
        domains_seen.add(domain)
        unknown = sorted(set(sensors) - set(catalog.sensors))
        if unknown:
            raise SiteError(f"{path.name}: robot {robot_id} lists unknown sensor type(s) {unknown}")
        robots[robot_id] = RobotSite(robot_id, domain, sensors)
    if not robots:
        raise SiteError(f"{path.name}: no robots")

    site = Site(
        robots=robots,
        latency_ticks=ticks(link.get("latency_s", 0.1)),
        heartbeat_ticks=ticks(link.get("heartbeat_s", 0.5)),
        missed_beats=int(link.get("missed_beats", 3)),
    )
    if site.latency_ticks < 1 or site.heartbeat_ticks < 1 or site.missed_beats < 1:
        raise SiteError(f"{path.name}: latency_s and heartbeat_s must be at least 0.1, missed_beats at least 1")
    return site
