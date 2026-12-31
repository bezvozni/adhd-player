"""The volume module: the single owner of the Windows volume (docs/adr/0009-one-owner-of-the-windows-volume.md).

Only this module writes the Windows master volume, and it tags its own changes. Its rules live in `volume.flow`, which
is pure: no I/O, no clock, no threads. The page only applies the gain it is given, reports whether music sounds and
draws the scale; the keys only send commands.
"""
