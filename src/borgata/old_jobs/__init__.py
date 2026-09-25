"""Old jobs: retrieval of a racket's similar past work for the contract (docs/PROJECT.md §12).

`index` builds the per-racket index from `git log`, `lexical` and `semantic` score it, and
`search` combines them. Nothing here ever reads or returns another racket's data.
"""
