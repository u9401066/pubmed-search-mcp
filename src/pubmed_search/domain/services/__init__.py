"""Domain service exports.

Design:
        This package exposes deterministic domain-facing services and abstract
        service contracts used by the domain and application layers.

Maintenance:
        Keep adapter selection, network calls, persistence, and implementation
        wiring in infrastructure and composition roots.
"""

from __future__ import annotations
