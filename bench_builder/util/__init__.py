"""Shared primitives for hashing, serialization, path safety, and process control.

Every helper here was previously copy-pasted across the modules in this package.
Consolidating them keeps the attestation-relevant behaviour (digest inputs, JSON
byte layout, timestamp spelling) defined in exactly one place.
"""
