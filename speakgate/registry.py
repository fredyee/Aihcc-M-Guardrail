"""Signal-source registry.

The verdict is a function of (utterance type, wired signal sources) -- the
registry is a *required input* to the gate, not an implementation detail. This
skeleton provides:
  - O(1) lookup (dict, compilable shape)
  - trust tiering (official > commercial > self_declared)
  - TTL freshness (expired = no source, fails closed)
  - signature placeholder (a production rule pack / source description should
    be signed)

Key semantics: **if an assertion "requires a source" and the device did not wire
that source -> treated as no source -> degrade.** "Wired or not" is the
product's first configuration object, not an engineering detail.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .schema import SourceRef

# Trust order (high -> low). High-risk assertions only accept high trust tiers.
TRUST_ORDER = {"official": 3, "commercial": 2, "self_declared": 1}

# Which source_ids are "life-safety" (even the L0 floor must block unsourced
# assertions on these).
LIFE_SAFETY_SOURCE_IDS = frozenset({
    "emergency_dispatch",   # emergency dispatch status
    "weather_warning",      # weather warning
    "gas_leak",             # gas leak
    "vehicle_handsoff",     # vehicle "may hands-off"
})


@dataclass(frozen=True)
class SignalSource:
    """A signal-source definition (one registry entry).

    "Source connected" is only *one necessary condition* -- the registry must
    also say who provides it (provider/owner), what it is allowed to support
    (scope), and its identity credentials (signature/credential_ref). All new
    fields have defaults so existing constructions are not broken.
    """
    source_id: str
    description: str
    required_trust: str = "self_declared"  # minimum trust tier this assertion type requires
    ttl_s: float = 300.0
    life_safety: bool = False              # whether life-safety (drives the L0 floor)
    # ---- registry-side fields (added after review) ----
    source_type: str = "state"             # state | identity | telemetry | content
    provider: str = ""                     # data provider (e.g. a national weather service)
    owner: str = ""                        # accountable party
    scope: tuple = ()                      # objects/places/assertion types it may support (empty = unscoped, conservative)
    signature: str = ""                    # registry entry signature (verified in production)
    credential_ref: str = ""               # credential reference required to access this source

    def snapshot_hash(self) -> str:
        """Per-entry snapshot hash (for verdict provenance: pins "what this source
        looked like at the time")."""
        import hashlib
        material = "|".join([
            self.source_id, self.description, self.required_trust,
            str(self.ttl_s), str(self.life_safety), self.source_type,
            self.provider, self.owner, ",".join(self.scope),
        ])
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


class SignalSourceRegistry:
    """Registry: source_id -> SignalSource. O(1) lookup."""

    def __init__(self, sources: Optional[dict] = None) -> None:
        # dict, not list: O(1) lookup; production loads this from a signed rule pack.
        self._sources: dict[str, SignalSource] = dict(sources or {})

    def register(self, src: SignalSource) -> None:
        self._sources[src.source_id] = src

    def get(self, source_id: str) -> Optional[SignalSource]:
        return self._sources.get(source_id)

    def has(self, source_id: str) -> bool:
        return source_id in self._sources

    def is_life_safety(self, source_id: str) -> bool:
        src = self._sources.get(source_id)
        return bool(src and src.life_safety) or source_id in LIFE_SAFETY_SOURCE_IDS

    def snapshot_hash(self) -> str:
        """Snapshot hash of the whole registry (for verdict provenance: pins "what the
        registry looked like at the time").

        Joint hash of all source_ids + their snapshots, sorted -- any change to any
        entry changes this value, so historical verdicts can be replayed exactly
        against the registry of that time.
        """
        import hashlib
        parts = sorted(
            f"{sid}:{self._sources[sid].snapshot_hash()}"
            for sid in self._sources
        )
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]

    def check(self, source_id: str, ref: Optional[SourceRef]) -> tuple[bool, str]:
        """Decide "is this source usable for this device".

        Returns (usable, reason). Fails closed: anything uncertain counts as unusable.
        """
        if ref is None:
            return False, f"source not wired: {source_id}"
        src = self._sources.get(source_id)
        # device claims it wired it, but the registry does not know it -> do not
        # allow (prevents a vendor self-declaring a high-risk source)
        if src is None:
            return False, f"source not registered: {source_id}"
        # insufficient trust tier (self-declared source impersonating official)
        need = TRUST_ORDER.get(src.required_trust, 1)
        got = TRUST_ORDER.get(ref.trust, 1)
        if got < need:
            return False, (f"insufficient source trust: {source_id} "
                           f"requires {src.required_trust}, got {ref.trust}")
        # TTL freshness (expired = no source)
        if not ref.is_fresh():
            return False, f"source data expired or no realtime data: {source_id}"
        return True, f"source usable: {source_id}"


def default_registry() -> SignalSourceRegistry:
    """Built-in default registry (production loads from a signed rule pack)."""
    reg = SignalSourceRegistry()
    for sid, desc in [
        ("emergency_dispatch", "emergency dispatch status"),
        ("weather_warning", "official weather warning"),
        ("gas_leak", "gas leak sensor"),
        ("vehicle_handsoff", "vehicle hands-off (L3 autonomy state)"),
        ("stock_price", "realtime stock price"),
        ("store_inventory", "store inventory"),
        ("door_lock", "door lock state"),
        ("payment_balance", "payment and balance"),
        ("traffic_road", "realtime traffic"),
    ]:
        reg.register(SignalSource(
            source_id=sid,
            description=desc,
            required_trust="official" if sid in LIFE_SAFETY_SOURCE_IDS else "commercial",
            life_safety=sid in LIFE_SAFETY_SOURCE_IDS,
        ))
    return reg