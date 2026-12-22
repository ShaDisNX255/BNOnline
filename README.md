# BN Online — Phase 3

First multiplayer overworld presence proof of concept, plus the requested remappable controls and remembered sign-in. Existing single-player cartridge gameplay remains isolated in each user's emulator. The server retains the Phase 2 save implementation.

The package contains no ROM, BIOS, copyrighted game art or audio, or emulator binaries. It requires the same player-provided verified US Gregar ROM and working mGBA / SDL2 DLLs used in Phase 1 and Phase 2.

## Windows quick start

1. Close all Phase 2 clients and stop the Phase 2 server. Keep the old folder intact.
2. Extract this ZIP next to `BN-Online-Phase-2`.
3. Run **Prepare-Phase3.cmd**. This uses SQLite's backup operation to copy the Phase 2 database into Phase 3, including existing accounts, real saves and their history. It also copies the two working Phase 2 runtime DLLs if missing. **Phase 2 progress is automatically carried over this time.** The user session tokens and slot leases are removed from the copy, so sign in again. No existing Phase 3 files are overwritten.
4. Run **Start-Server.cmd**. Keep its console open. The local browser still provides the old fixture account registration page. Registration/login there takes over that account's active session, so use a different account when creating a second test player.
5. Run **Start-Client.cmd**, sign in, select a validated ROM and slot. Set remaps via **Controls…** and enable **Remember password on this PC** if desired.
6. For multiplayer, use two different accounts on this same server; two sessions on a single account are still mutually exclusive.

Python 3.11+ x64 with Tk is required. No pip packages, additional runtime DLLs, or administrator rights are needed. If DLLs weren't found, run **Setup-Windows.cmd** or copy the existing working DLLs to this folder's `runtime` directory. If your Phase 2 folder has another location:

```powershell
py -3 .\prepare_phase3.py --phase2 "C:\path\to\BN-Online-Phase-2"
```

If you configured a custom database location, migrate that database **before** starting the new Phase 3 server:

```powershell
py -3 .\support.py migrate-phase2 "C:\path\to\phase2.sqlite3"
```

This requires an absent destination database. Never overwrite a populated Phase 3 database. If you use a non-default server port, set it for both client and server (`py -3 .\server.py --port 8766 --no-browser` and `py -3 .\client.py --port 8766`).

The service still binds to loopback exclusively. Do not expose this plain HTTP development listener publicly.

## Controls and saved login

Open **Controls…** from the launcher. Choose a keyboard key and/or a standard SDL GameController button for each GBA input, then Save. "Unbound" disables that device's binding. Duplicate bindings on the same device are rejected. Defaults restores the original mapping when you press Save. Esc is reserved for exiting the emulator; it cannot be remapped. Both the keyboard and the first SDL-recognized gamepad can control the focused game window. A recognized controller may be plugged in later; it is detected automatically. Left stick directions and triggers can be bound as digital buttons. Generic joysticks lacking SDL's GameController mapping are not supported yet.

| GBA | Keyboard default | Gamepad default (SDL names) |
|---|---|---|
| Up, Down, Left, Right | Arrow keys | D-pad |
| A | X | A / Cross |
| B | Z | B / Circle |
| L | A | Left shoulder |
| R | S | Right shoulder |
| Start | Enter | Start / Options |
| Select | Backspace | Back / Share |
| Exit | Esc | Close game window |

The selected ROM path, latest successful account name, slot and control mappings persist locally in `data/client-settings.json`. The ROM itself is neither copied nor uploaded. A new or moved ROM is verified again before use.

The **Remember password on this PC** checkbox is opt-in. After a successful sign-in, Windows DPAPI encrypts the password for the current Windows user; the settings contain ciphertext, not the plaintext password. Reopening this launcher on that Windows account fills the masked password field. No machine-wide protection flag is used. Other applications running under the same Windows identity may be able to access it, so enable this only on a trusted PC with a private Windows login. This is not a cross-device login token, nor does it extend the server's session lifetime. Passwords are never written in plaintext to the settings file. Uncheck the box to delete the stored credential, or click **Forget login** to remove the saved username and password. If decryption fails, enter the password normally; the client does not fall back to plaintext storage. The server receives login credentials through the existing loopback account endpoint. Actual DPAPI testing is Windows-only.

Each extracted client directory keeps its own preferences. To keep separate remembered logins for the two-player test, extract a second copy of the client, copy its two DLLs, and connect only its client to the first running server. Do not start another server on that port. If launching both clients in one folder, the last successful login becomes the remembered account for the next launch.

## Multiplayer acceptance test

1. Verify that the existing Phase 2 save loads, save normally, wait for **Saved to server**, and confirm Continue after restart.
2. Remap A and B to unused keys, Save, launch, and verify they work. Close and reopen the launcher to verify persistence. Reset defaults or retain your setup. If a controller is available, try its D-pad/A/B and change one binding.
3. Check **Remember password on this PC** and log in with your test account. After closing the game, the launcher should prefill your username, masked password, ROM location, and slot. Click Forget login and verify credentials are cleared after reopening (ROM and controls stay).
4. Open a second account using the server's local registration page, then run a second client with the new account and its own save.
5. Bring both characters into the **same room or area**. The console should print `Read-only work RAM mapped: 0x02000000, 0x03000000` and a `Presence map: GG:NN` line. Both clients should show the other's colored original marker/name when nearby. Walking should update the peer's position smoothly; it should not move the local player or affect dialogue, NPCs, story flags or collisions.
6. Move one character between maps; the other marker should disappear, then return upon meeting on the same map. Start a battle or open the PET menu; the player's published presence should disappear outside overworld mode. Return to the map.
7. When dialogue appears, the local client hides its overlay rather than drawing markers over the text. A remote client on the same map can continue seeing the talking player's overworld position. Scripted map movement can update positions without broadcasting the script itself.
8. Close a client, sign in on the same account from another client, or stop the server. Peer markers should disappear when their session is revoked or after the short expiry. On server restart, valid sessions resume and republish their positions. Saves remain server-authoritative.

If markers are absent despite both clients reaching the same map, send the consoles from both clients, particularly the `Read-only work RAM mapped` and `Presence map` lines. If the core does not export the expected RAM descriptors, presence fails closed while saving and gameplay still work. This first live test also lets us calibrate actual map/camera behavior before adding polished remote avatars.

## Architecture and limitations

- Positions are sampled on the emulator thread after each frame through read-only, bounds-checked memory descriptors supplied by mGBA. The client accepts only the exact EWRAM/IWRAM ranges. It does not assume the generic libretro memory-size response covers the entire GBA work RAM. Unsupported RAM regions, transitions, title screens and battle/PET modes are hidden.
- Source references for the documented Gregar-specific offsets and camera projection: [Cyberworld Endless v0.29.2 BN6 fields](https://github.com/saschb2b/Mega-Man-Battle-Network-Cyberworld-Endless/blob/v0.29.2/src/emu/bn6.h), [camera fields](https://github.com/saschb2b/Mega-Man-Battle-Network-Cyberworld-Endless/blob/v0.29.2/src/emu/bn6_forms.h), [map projection](https://github.com/saschb2b/Mega-Man-Battle-Network-Cyberworld-Endless/blob/v0.29.2/src/gfx/map_label.c). [mGBA libretro memory maps](https://github.com/libretro/mgba/blob/0756cfb/src/platform/libretro/libretro.c) provide the actual mapped buffers. The adapter is original Python and includes no game assets.
- The same authenticated network worker that performs checkpoint uploads relays presence at approximately 10 Hz on loopback. Only the account's active slot lease may publish. Clients send map group/number, fixed-point coordinates converted to whole world units, facing, and movement state. Players receive up to 32 nearby peers in their exact game/map room, with a short expiry. Position updates are ephemeral and not part of the save database. Saves take priority over presence; receipt retries and revision checks still work.
- The SDL renderer interpolates peer positions and projects them using the local displayed camera. Remote actors are original geometric markers with names. They are overlays only, not game-engine NPCs, and do not collide with, interact with, occlude behind scenery, or change the original game. This is deliberate: first verify movement/positioning without introducing game hooks or copying existing game sprites. No PvP, trade, chat, friends or customization is implemented here.
- Position values and room IDs are client-reported. Map changes, different story phases and cutscenes may reveal edge cases on real cartridges; only the supported map groups are shown. No client-reported pose or opaque SRAM should be trusted for a public economy or anti-cheat system. Real game-state validation is future work.
- The Phase 3 server shares the Phase 2 account, save revision and lease tables. Its new presence handshake prevents accidentally playing Phase 3 against an earlier service. The new database is a separate copy from Phase 2; further progress on one server does not automatically synchronize back to the earlier server.
- This still is a local development prototype. Public networking, TLS, security hardening, server-side economy validation, monitoring and load testing remain pending.

## Save support

The real cartridge images and revisions remain in `data/local.sqlite3`. Actual saves are separate from the old fixture lab, and they are never saved to a local client-side `.sav` file. The previous revision is retained; writes commit before receipt, and pending requests retry with exactly the same identifier. Save in-game, wait for a server receipt before closing. The stable-image detection remains a one-second heuristic. If the client dies before an upload commits, unsaved progress cannot be recovered.

Use the same operator-only recovery commands as Phase 2:

```powershell
py -3 .\support.py cartridge-history shadisnx255 1
py -3 .\support.py backup ".\backups\phase3-before-restore.sqlite3"
```

For example, restore revision 2 when the **actual current** revision is 4 (verify history first):

```powershell
py -3 .\support.py cartridge-restore shadisnx255 1 2 --head 4 --reason "Recover prior checkpoint"
```

This creates revision 5 and invalidates the active session; the whole earlier history remains. This is whole-save rollback, not item or Zenny reconciliation. Keep independent server backups.

## Tests

```powershell
py -3 -m unittest -v test_presence test_cartridge test_server
```

Development environment: **37 passed, 1 skipped** (Windows-only DPAPI roundtrip). This includes the 29 Phase 2/Phase 0 regression tests; account migration with real-format fixture SRAM; two-account movement, map isolation, TTL, lease revocation and validation; read-only synthetic core work RAM and camera projection; original marker rendering using real SDL dummy drivers and a second real TCP client; and settings/remaps using generated fixtures. The SDL/compiled-core tests run on Linux and are skipped on Windows. The Windows UI, physical gamepad, actual DPAPI encryption and real Gregar live alignment require the user's acceptance test. No game ROM or proprietary assets are included in the tests.
