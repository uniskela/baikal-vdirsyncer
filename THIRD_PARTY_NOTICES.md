# Third-party software and public image distribution

The MIT licence in this repository applies to the original bridge code and its documentation, not to independently licensed software in the container.

| Component | Version / reference | Upstream licensing and source |
| --- | --- | --- |
| Baïkal | 0.13.0 | [GPL-3.0-only declaration](https://github.com/sabre-io/Baikal/blob/0.13.0/composer.json); [source](https://github.com/sabre-io/Baikal/tree/0.13.0); [licence](https://github.com/sabre-io/Baikal/blob/0.13.0/LICENSE) |
| vdirsyncer | 0.21.0 | [BSD-3-Clause source and licence](https://github.com/pimutils/vdirsyncer/tree/v0.21.0); verbatim notice in [licenses/vdirsyncer.txt](licenses/vdirsyncer.txt) |
| Container base | `bfren/baikal:baikal0.13.0-3.0.5@sha256:67e0d878cafac051014fbcf35318133e19ba1b6d6926e0bc63fc750e021e9922` | [Image metadata](https://hub.docker.com/r/bfren/baikal); [build source at `4016d223`](https://github.com/bfren/docker-baikal/tree/4016d223faf3a808f003a21923268e181e7dc868) |
| Build tooling image | `composer:2.11.3@sha256:5b2137f112f939a92788ceb5e55f54859d9dbf467a44037cf7760bdda949f365` | Build-only; not retained as the runtime parent |
| sabre/dav | bundled with Baïkal | [BSD-3-Clause source](https://github.com/sabre-io/dav) |

The upstream Baïkal project declares GPL-3.0-only in its release composer metadata; some individual legacy headers refer to GPLv2-or-later. Preserve the original notices. The container also includes transitive Python, PHP and Alpine system dependencies under their own licences. The [dependency build and audit record](docs/dependency-hardening.md) identifies the pinned package and source revisions, including the replacement Twig and Symfony YAML sources, and describes the retained licence inventory. Notices shipped in the image live under `/opt/bridge/licenses/`.

## vdirsyncer 0.21.0 patch

The Dockerfile applies [vdirsyncer-0.21.0.patch](vdirsyncer-0.21.0.patch) to the installed 0.21.0 wheel and installs [dav_transport.py](dav_transport.py) as `vdirsyncer.storage.bridge_transport`. The patch wires the same transport into CLI and Python CalDAV operations, validates discovery and item links before use, and aborts missing iCloud collection handling before the CLI prompt. The original BSD-3-Clause notice is included verbatim in the image. The patch and transport source are also included under `/opt/bridge/`. [Upstream notice](licenses/vdirsyncer.txt)

## Redistribution checklist (resolved for AMD64 publication)

These items close the pre-publication gaps for the **linux/amd64** image built from this repository’s Dockerfile and locks. GHCR publication still requires flipping [`.github/publish-enabled`](.github/publish-enabled) after maintainer approval ([publication status](docs/publication-status.md)).

| Requirement | How it is satisfied |
| --- | --- |
| Inventory every distributed component and licence | CycloneDX SBOM and Trivy licence summary from the validation workflow; Alpine/Python/Composer locks under [`build/`](build/); runtime package inventory via [`scripts/check-runtime-dependencies.sh`](scripts/check-runtime-dependencies.sh). |
| Preserve copyright notices and licence texts | `LICENSE`, this file and `licenses/vdirsyncer.txt` are copied into `/opt/bridge/licenses/` and attached to GitHub releases when publication is enabled. |
| Complete corresponding source for GPL and other source-requiring components | [`scripts/assemble-corresponding-source.sh`](scripts/assemble-corresponding-source.sh) builds a release asset containing the rebuild inputs, Baïkal 0.13.0 sources, vdirsyncer 0.21.0 sources, the bfren build tree, Dockerfile `ADD` archives (checksum-verified), and the AMD64 APK lock. |
| Verify exact base digest and upstream versions | Dockerfile pins the bfren and Composer digests above; CI writes `base-digests.json` and fails if the `FROM` lines drift. Twig/YAML/pip inputs use `ADD --checksum=…`. |
| Inherited base layers (superseded nginx/libxml2/Twig/YAML bytes) | Disclosed in the corresponding-source `INHERITED_LAYERS.md` / `MANIFEST.json`. Runtime uses the Stage 2B upgraded copies; lower-layer bytes remain and are covered by the base digest, bfren tree, Baïkal archive and APK lock. |
| Review redistribution restrictions | No additional field-of-use restriction is asserted beyond each component’s licence. The public image must ship with the SBOM, notices and corresponding-source archive produced for that digest. |

**v0.1.0** remains a source-only Git tag (local build). Automated GHCR publication is implemented but **disabled** until `.github/publish-enabled` is set to `true`. See [GNU GPL FAQ](https://www.gnu.org/licenses/gpl-faq.html).
