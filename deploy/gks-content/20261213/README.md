# GKS first-steps introduction link — review only

**Do not apply this editorial update before review and deployment approval.**
It has not been applied to production. These files are a content proposal,
not an automatic migration or a replacement for the generic wiki seed.

The target is the existing wiki page `como-entrar-en-gks` (captured page ID
53). `after.md` preserves its full captured body and appends one
**Preséntate aquí** link to step 4. The destination is the existing
introduction thread, through login with `next=/boards/post/2`. No board,
thread or publication is created by this package.

## Review and apply later

1. Review `minimal.patch`, `after.md` and `manifest.json`. The public
   read-only source capture is recorded in the manifest. Hashes are SHA-256
   of the exact body encoded as UTF-8, without whitespace or newline
   normalization; the Markdown file has no UTF-8 BOM. The scoped Git
   attributes preserve its captured CRLF bytes and the patch bytes.
2. Before any edit, retrieve the exact stored page body using the same
   read-only projection as the capture and calculate its hash in the same
   way. Do not hash a browser textarea: it normalizes line endings. It must equal
   `preimage_sha256`. If it already equals `postimage_sha256`, the change is
   present: stop without creating another revision. If it matches neither,
   stop and review the intervening edits; do not overwrite them.
3. After approval, use the existing wiki editor to replace only the body
   with `after.md`, preserving the page identity and normal revision
   history. Use an edit summary such as `Link first steps to the existing
   introduction thread`. Do not update SQLite directly or delete/reseed
   the page. A normal wiki edit also maintains its outgoing links and
   rendered content through the application's existing path.
4. Read the saved page and confirm `postimage_sha256`, one visible
   **Preséntate aquí** link, and the unchanged surrounding content. With a
   normal verified account, follow it to thread 2; without a session,
   confirm login retains that destination. Recheck at 390 px and desktop.

The patch is a reversible review aid against a temporary
`como-entrar-en-gks.md` containing the captured body. Reversing the patch
does not authorize a production rollback: any later editorial rollback
must also use the wiki editor and preserve revision history.

Registration policy, account permissions, the other wiki statements and
the existing introduction thread remain unchanged by this package.
