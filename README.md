# bitcu-hf-repo-probe

Before you depend on a model repository, look at it without pulling it: which commit, which
files, how big, under which license, and whether the small files you download are the ones the
Hub says they are.

`hf-repo-probe` is a read-only probe of one repository at one pinned commit. It uses only the
Python standard library.

## Use

```bash
pip install .
hf-repo-probe ORG/MODEL <40-character commit> new_dir --file config.json --file tokenizer_config.json
```

- The revision must be a full commit hash. A branch name is refused, so the probe is pinned.
- `new_dir` must not exist. If it does, nothing is touched (exit `5`).
- Only the files you name with `--file` are downloaded. With no `--file`, it only lists.
- `--max-bytes N` (default 64 MiB) is a ceiling per response. Larger files are not downloaded.

It writes:

- `new_dir/api.json`: the API answer, byte for byte
- `new_dir/files/...`: the files you asked for
- `new_dir/probe.json`: the file list, the declared license, and for each downloaded file its
  size, sha256, git blob sha1 and whether it matched what the API declared

## What is checked

- The API answered for the commit you asked for, not another one.
- LFS files: sha256 of the download equals the LFS sha256 the API declared.
- Other files: git blob sha1 of the download equals the `blobId` the API declared, when there is one.
- A file with no declared hash is hashed and reported as `not comparable`, never as verified.

Exit codes: `0` read and consistent · `4` not what was asked for (other commit, missing file,
hash or size mismatch) · `5` output directory exists · `6` network or file error · `2` usage.

## What this does not prove

- That the publisher is who you think. The hashes are compared with what the same Hub declared.
- Anything about files you did not name.
- Anything about what the model does.

## Tests

```bash
python -m unittest discover -s tests
```

The eight tests run against a local HTTP server that stands in for the Hub. They use no network.

## Español

`hf-repo-probe` mira un repositorio de modelos de Hugging Face en un commit fijo, sin bajar los
pesos: lista los archivos y sus tamaños, anota la licencia declarada y baja solo los archivos que
se le nombran, comprobando su hash contra el que declara la propia API. Escribe en una carpeta
nueva y se niega si ya existe. No prueba quién publicó el repositorio.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
