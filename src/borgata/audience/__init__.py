"""An Audience: Don talks to Jimmy, and Jimmy talks back (docs/PROJECT.md §8.10).

Two pieces, kept apart the same way the Underboss engine is kept apart from its agent:

- ``ear`` hears and speaks. It never imports a language model.
- ``turn`` is one bounded answer. It is a separate process, spawned by name, so the
  engine never imports it either.

Jimmy is his name. Underboss stays the role.
"""
