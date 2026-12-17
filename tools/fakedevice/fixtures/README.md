Entity lists dumped from the real TECHO5 component registry (`echod/internal/component/all`,
`component.Default().Entities()` and `.Actions()`), one file per model:

| file | build tags | model reported |
|---|---|---|
| biscuit.json | `-tags dot` | Echo Dot 2 (biscuit) |
| cannoli.json | `-tags dot,cannoli` | Echo Dot 5 (cannoli) |
| cronos.json | none | Echo Show 5 2nd gen (cronos) |

Regenerate: add a throwaway `_test.go` that marshals the registry (via `go test -overlay`, so the echod
tree is untouched), cross-compile with `GOOS=linux GOARCH=arm64 go test -c`, and run the binary on Linux
(the Dot's hardware packages only build for linux).
