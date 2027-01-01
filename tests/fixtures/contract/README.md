# Contract fixtures

Protocol facts the contract tests (`tests/contract/`) hold both the client and the
simulator to. Only `hardware_u2p_3.15a.json` is a capture from real hardware (sanitized, read-only requests, made with `tests/hardware/capture.py`). Of the other files none is: every example value
was written by hand for this project, following the shapes the upstream sources document.
Each file carries a `provenance` object naming its source, what it shows, and
`"synthetic": true`.

Upstream sources are the `GideonZ/1541ultimate` firmware repository and the
`1541u-documentation` repository. No upstream text is reproduced here.

| File | Derived from | Content |
| --- | --- | --- |
| `rest_endpoints_u2.json` | `1541ultimate/doc/api/rest_api_openapi_u2.yaml` | generated inventory: method, path template, operation id, query parameters, response codes |
| `version.json`, `info_u2p.json`, `info_u64.json` | `1541u-documentation/api/api_calls.rst`, `software/api/routes.cc` | `GET /v1/version`, `GET /v1/info` |
| `configs_categories.json`, `configs_category.json`, `configs_item.json` | `api_calls.rst`, `software/api/route_configs.cc` | category list, category values, item detail |
| `drives.json` | `api_calls.rst` | `GET /v1/drives` |
| `forbidden.json` | `api_calls.rst`, `software/api/routes.cc` | the 403 answer while a network password is set |
| `ident_json.json`, `ident_csv.json` | `1541u-documentation/howto/discovery.rst`, `software/network/socket_dma.cc` | UDP ident requests and replies, 32-byte token cut |
| `ftp_listing.json` | `software/network/ftpd.cc` | `LIST` and `MLSD` line formats |
| `tcp_framing.json` | `software/network/socket_dma.cc` | `SOCKET_CMD_*` frame headers |

## Regenerating the inventory

`rest_endpoints_u2.json` was generated from upstream commit
`d56825fdef7b07c137f35bbe1d1830f92c82a360` of `GideonZ/1541ultimate`
(OpenAPI `info.version` `1.0`):

```sh
uv run python tools/openapi_inventory.py \
    --input .cache/upstream/1541ultimate/doc/api/rest_api_openapi_u2.yaml \
    --output tests/fixtures/contract/rest_endpoints_u2.json
```

`tests/contract/test_inventory.py` regenerates it in memory when the upstream checkout is
present and fails if it differs from the committed file.
