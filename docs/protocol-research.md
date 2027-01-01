# Protocol research

What u2pctl knows about the Ultimate's network protocols, where each fact comes from, and
what is still unconfirmed. Read-only behaviour was checked on one Ultimate II+ with firmware
3.15a; see [hardware-validation.md](hardware-validation.md).

## Sources reviewed

| Source | Revision | Used for |
| --- | --- | --- |
| [GideonZ/1541ultimate](https://github.com/GideonZ/1541ultimate) (firmware, GPL-3.0) | `d56825fdef7b07c137f35bbe1d1830f92c82a360` | REST routes, ident service, command socket, FTP daemon, updater, product tables |
| [GideonZ/1541u-documentation](https://github.com/GideonZ/1541u-documentation) | `33e03cdb1284b01ea44d32ca082ff2b2a2239118` | REST API and discovery how-to, version history of features |
| [GideonZ/ultimate_releases](https://github.com/GideonZ/ultimate_releases) | `fd634896c27a575dfdb65eb9195121061c93605f` | release archive naming and contents |
| [GideonZ/MicroHttpServer](https://github.com/GideonZ/MicroHttpServer) (firmware submodule `software/httpd`) | `0164c1273aa5d106a7997e27259812c765e9c8f4` | request target parsing and URL decoding |

The firmware source is the authority; where the documentation disagrees with it, the source
wins and the difference is listed under [Open questions](#open-questions). The sources were
read to establish facts about the protocols. No code, text or data from them is part of
u2pctl, and no third-party client implementation was consulted.

Evidence levels used below:

- **source**: read in the firmware source at the revision above.
- **docs**: stated in the upstream documentation.
- **hardware**: observed on a device. So far: the read-only operations listed in
  [hardware-validation.md](hardware-validation.md), on an Ultimate II+ with firmware 3.15a.

## Ports and services

| Service | Port | Since | Can be disabled | Evidence |
| --- | --- | --- | --- | --- |
| REST API over HTTP | TCP 80 | 3.11 | "Web Remote Control Service" (3.12+) | source, docs |
| Ident (discovery) | UDP 64 | 3.11 | "Ultimate Ident Service" (3.12+) | source, docs |
| Command socket ("DMA service") | TCP 64 | before 3.11 | "Ultimate DMA Service" | source |
| FTP | TCP 21, passive data 51000-61000 | before 3.11 | "FTP File Service" | source |
| Telnet remote menu | TCP 23 | before 3.11 | "Telnet Remote Menu Service" | source |

All of them are plain text. None offers encryption.

## Authentication

One "Network Password" (category "Network Settings"), introduced in 3.12. Empty means no
authentication. (source, docs)

| Service | How the password is presented | Wrong or missing password |
| --- | --- | --- |
| REST | header `X-Password` | `403` with `{"errors":["Forbidden."]}` on a route that exists |
| FTP | `PASS`; any `USER` is accepted | `530` |
| Command socket | command `0xFF1F` with the password as payload, answered by one byte, 1 or 0 | other commands close the connection |
| Telnet | interactive `Password:` prompt | — |
| Ident | none: it always answers, and says `password_protected` when a password is set | — |

## REST API

Source: `software/api/routes.h`, `routes.cc`, `route_*.cc`, `software/httpd`.

### Requests

- Target: `/v1/<route>/<path>:<command>?<arguments>`.
- The firmware splits the raw target at `?`, then `:`, then `/`, and only then URL-decodes
  each path element and each argument name and value. `+` decodes to a space. u2pctl
  therefore percent-encodes every reserved character inside an element (`:`, `/`, `+`, `?`,
  `&`, `=`, `%`, space).
- Uploads are `multipart/form-data` or a raw `application/octet-stream` body. u2pctl sends
  the raw form.
- Every response closes the connection.

### Responses

- JSON responses always contain an `errors` list. A non-empty list is a failure whatever the
  HTTP status.
- `203` is used for "done, nothing to return".
- An unknown route or command is answered with a bare `404` without a body. u2pctl reports
  that as *unsupported by this firmware*.
- `POST` without a body: `412`. Parameter errors: `400`. Subsystem errors map to `404`
  (file not found), `415` (unsupported format), `423` (locked), `501` (not on this
  hardware), `503` (subsystem missing).

### Operations

| Operation | Request | Evidence |
| --- | --- | --- |
| API version | `GET /v1/version` | source, docs |
| Device information | `GET /v1/info` | source, docs |
| Configuration categories | `GET /v1/configs` | source, docs |
| Category values | `GET /v1/configs/<category>` | source, docs |
| Item details (current, default, range or choices) | `GET /v1/configs/<category>/<item>` | source, docs |
| Set one item | `PUT /v1/configs/<category>/<item>?value=` | source, docs |
| Set several items | `POST /v1/configs` with a JSON body | source, docs |
| Save to / load from flash, reset to defaults | `PUT /v1/configs:save_to_flash`, `:load_from_flash`, `:reset_to_default` | source, docs |
| Drives | `GET /v1/drives` | source, docs |
| Mount, remove, unlink, reset, on, off, ROM, mode | `PUT /v1/drives/<drive>:mount?image=&type=&mode=`, `:remove`, `:unlink`, `:reset`, `:on`, `:off`, `:load_rom?file=`, `:set_mode?mode=`; `POST …:mount` with the image as body | source, docs |
| Machine | `PUT /v1/machine:reset`, `:reboot`, `:pause`, `:resume`, `:poweroff`, `:menu_button` | source, docs |
| Memory | `GET /v1/machine:readmem?address=&length=`, `PUT /v1/machine:writemem?address=&data=`, `POST /v1/machine:writemem?address=` | source, docs |
| Run programs | `PUT /v1/runners:run_prg?file=`, `:load_prg`, `:run_crt`, `:sidplay`, `:modplay`; `POST` with the file as body | source, docs |
| File information | `GET /v1/files/<path>:info` | source, docs |
| Create disk images | `PUT /v1/files/<path>:create_d64`, `:create_d71`, `:create_d81`, `:create_dnp` | source, docs |
| Data streams, debug register | `/v1/streams/…`, `/v1/machine:debugreg` (Ultimate 64 only; not wrapped by u2pctl) | source |

Details that shape the client:

- `GET` on configuration treats names as case-insensitive wildcard patterns and `PUT` sets
  the first match. `POST` takes exact names. u2pctl reads with the name and keeps only the
  exact match, and writes through `POST` only.
- `POST /v1/configs` applies every item it accepts and reports the others in `errors` with
  status `400`. A write is therefore not atomic; u2pctl reads every change back.
- Settings live in memory until `save_to_flash`. `reset_to_default` also changes memory only.
- Informational items are not listed. The network password is returned as an ordinary
  string, so u2pctl treats it as a secret on its side.
- `machine:reboot` resets the C64 and re-initialises the cartridge. The Ultimate's own
  application keeps running. There is no REST call that restarts the Ultimate.
- `machine:poweroff` exists on the Ultimate 64 only.
- `drives/<drive>:set_mode` with anything but 1541 is refused on the Ultimate II.

## Ident (discovery)

Source: `software/network/socket_dma.cc`, documentation `howto/discovery.rst`.

A datagram to UDP port 64, unicast or broadcast. If it starts with `json`, the reply is a
JSON object:

| Field | Meaning | Always present |
| --- | --- | --- |
| `product` | product name and version text | yes |
| `firmware_version`, `fpga_version` | versions | yes |
| `core_version` | FPGA core | Ultimate 64 only |
| `hostname`, `menu_header` | as configured | yes |
| `your_string` | the request text, cut at 32 bytes | yes |
| `unique_id` | configured unique id | when one is configured |
| `password_protected` | `true` | when a password is set |

Any other request gets a comma-separated line (`request,hostname,menu_header`). u2pctl only
uses the JSON form, puts a random token in the request and ignores replies that do not echo
it. It sends to the broadcast address of each local interface, or to the addresses it is
given; it never scans a subnet.

## Command socket (TCP 64)

Source: `software/network/socket_dma.cc`. Frame: command (16 bit, little endian), length
(16 bit, little endian; three commands carry one more high length byte), payload.

| Command | Code | Payload | Wrapped by u2pctl |
| --- | --- | --- | --- |
| Load PRG | `0xFF01` | PRG file | `load_prg(run=False)` |
| Load and run PRG | `0xFF02` | PRG file | `load_prg()` |
| Type keys | `0xFF03` | PETSCII text | `type_keys()` |
| Reset C64 | `0xFF04` | — | `reset()` |
| Wait | `0xFF05` | delay | no |
| Write memory | `0xFF06` | address + data | `write_memory()` |
| Write REU / kernal, jump | `0xFF07`-`0xFF09` | | no |
| Mount / run disk image | `0xFF0A`, `0xFF0B` (24-bit length) | image | `mount_image()` |
| Power off | `0xFF0C` | — | `poweroff()` (Ultimate 64) |
| Run cartridge | `0xFF0D` (24-bit length) | CRT file | `run_crt()` |
| Identify | `0xFF0E` | — ; answers a length byte and the menu header | `identify()` |
| Authenticate | `0xFF1F` | password; answers 1 or 0 | automatic |

Only `reset` is reachable from the command line (`machine reset --legacy`); the rest is a
library feature. The socket gives no result for most commands, so u2pctl prefers REST.

## FTP

Source: `software/network/ftpd.cc`.

- Commands: `USER PASS QUIT PORT PASV CWD CDUP PWD XPWD NLST LIST MLST MLSD RETR STOR NOOP
  SYST ABOR TYPE RNFR RNTO MKD XMKD RMD XRMD DELE SIZE FEAT`.
- Missing: `REST`, `APPE`, `EPSV`, `MDTM`. Transfers cannot be resumed, so u2pctl restarts
  them, and it verifies by size and optionally by reading the file back.
- The root directory lists the storage devices (`Flash`, `Temp`, and removable storage
  under names such as `Usb0` or `USB1`). Files cannot be created in the root.
- u2pctl lists with `MLSD` and falls back to parsing `LIST`.

## Telnet

Port 23 serves the Ultimate's menu as a VT100 screen for a person. It has no machine
interface, so u2pctl does not wrap it. Use any Telnet client: `telnet <host>`.

## Firmware updates

Source: `software/application/update`, `software/filetypes/filetype_u2p.cc`, `product.cc`.

- An update is a file on the device's storage that a person runs from the Ultimate menu
  ("Run Update"). The updater replaces the running application, asks "Flash Runtime?" on
  the C64 screen, writes the flash, then asks for the machine to be switched off.
- No network service starts an update or answers its prompts. u2pctl therefore stages the
  file and stops there.
- The updater accepts a file by its extension, and for the multi-target container by the
  product family in its header:

  | Model | Extension | Product family |
  | --- | --- | --- |
  | Ultimate II+ | `.u2p` | `Ultimate_NiosII` |
  | Ultimate II+L | `.u2l` | `Ultimate RiscV` |
  | Ultimate 64, 64 Elite | `.u64` | `U64MK1` |
  | Ultimate 64 Elite II | `.ue2` | `U64MK2` |
  | Ultimate II | `.u2r` (RISC-V) or `.u2u` (MicroBlaze) | `Ultimate_RiscV` |
  | any | `.cfw` | named in the header |

- Chunked images start with a 12-byte header: load address, length, start address (32 bit,
  little endian). The multi-target container puts `DE AD 15 41`, a 16-byte family and a
  16-byte product name in front.
- Releases are zip archives in the `ultimate_releases` repository. Upstream publishes no
  checksums or signatures. See [firmware.md](firmware.md).

## Differences between models and firmware versions

| Fact | Evidence |
| --- | --- |
| REST and ident need 3.11; the network password and service switches need 3.12 | docs |
| `/v1/info` gained `git_commit_hash`, `ethernet_mac`, `wifi_mac` in 3.15 | source history, docs |
| `core_version`, power off, data streams, debug register: Ultimate 64 family only | source |
| The Ultimate II drive emulation is 1541 only | source |
| An unmatched configuration category answers 404 now, and an empty 200 in older firmware | source |

[compatibility.md](compatibility.md) turns this into a support matrix.

## Limitations

- No network-started firmware update and no remote restart of the Ultimate itself.
- No encryption or integrity protection on any protocol.
- Configuration writes are not transactional.
- FTP has no resume, no modification-time query and no checksum command.
- The command socket acknowledges almost nothing.

## Open questions

These need a device to settle. Each has a check in
[hardware-validation.md](hardware-validation.md).

1. **API version.** The source reports `"1.0"` while the documentation's example shows
   `"0.1"`. Firmware 3.15a reports `"0.1"` (hardware); where it changes is unknown.
   u2pctl accepts any value.
2. **`product` in `/v1/info`.** Settled for 3.15a: the bare product name (hardware).
   u2pctl also parses name and version together.
3. **Paths in `/v1/files/…`.** Settled for 3.15a: one URL-encoded element works
   (hardware), and is what u2pctl sends.
4. **Network behaviour of `machine:reboot`.** The source suggests the network stays up.
5. **Whether the network password is readable** through `GET /v1/configs/Network Settings`
   on every firmware version. On 3.15a the item is listed (hardware; it was empty).
6. **Command socket `identify` and `authenticate`:** the first firmware version with each.
   `identify` works on 3.15a (hardware).
7. **The firmware version at which an unmatched category started to answer 404.**
   3.15a answers 404 (hardware).
8. **Drive names.** 3.15a lists the software IEC drive as `IEC Drive` and also lists
   `Printer Emulation` (hardware), where the source at the reviewed revision uses
   `softiec`. Which name commands accept on which version is unknown.
9. **Storage names.** The USB stick appeared as `USB1` (hardware) while firmware defaults
   refer to `/Usb0`. Whether paths are case-sensitive is unknown.
10. **Everything that changes a device** is still unverified on hardware.
