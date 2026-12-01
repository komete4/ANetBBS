# GKS BBS production source reference

This snapshot preserves the application, build recipes and tests of the frozen
GKS runtime source `45fcba8df40f2e38773a937362172a1d4ebc2ee6` as Git blobs.
That exact commit and its private history are held separately. This snapshot
has a single already-public parent, `d038e319080d45fe37a0638f25b34930acf0b259`.
The only differences from the frozen source tree are two omitted private review
reports and this provenance file. This branch is a source reference for the
running code. The running image was built from the frozen source.

The recorded local image ID is
`sha256:512b7901c1ed84d5784f91ce1432c89f7e9ac25c138de83eb9cdc37f38839f31`.
For a rebuild, export Git with LF line endings and use
`docker build -f docker/Dockerfile --target k4-web .`.
Record and validate the new image ID. Production variables, deployment state,
and the frozen bundle are maintained separately.
