# Third-party software and public image distribution

The MIT licence in this repository applies to the original bridge code and its documentation, not to independently licensed software in the container.

| Component | Version / reference | Upstream licensing and source |
| --- | --- | --- |
| Baïkal | 0.13.0 | [GPL-3.0-only declaration](https://github.com/sabre-io/Baikal/blob/0.13.0/composer.json); [source](https://github.com/sabre-io/Baikal/tree/0.13.0); [licence](https://github.com/sabre-io/Baikal/blob/0.13.0/LICENSE) |
| vdirsyncer | 0.21.0 | [BSD-3-Clause source and licence](https://github.com/pimutils/vdirsyncer/tree/v0.21.0); verbatim notice in [licenses/vdirsyncer.txt](licenses/vdirsyncer.txt) |
| Container base | bfren/baikal:baikal0.13.0-3.0.5 | [Image metadata](https://hub.docker.com/r/bfren/baikal); [build source](https://github.com/bfren/docker-baikal) |
| sabre/dav | bundled with Baïkal | [BSD-3-Clause source](https://github.com/sabre-io/dav) |

The upstream Baïkal project declares GPL-3.0-only in its release composer metadata; some individual legacy headers refer to GPLv2-or-later. Preserve the original notices. The container also includes transitive Python, PHP and Alpine system dependencies under their own licences. The [dependency build and audit record](docs/dependency-hardening.md) identifies the pinned package and source revisions, including the replacement Twig and Symfony YAML sources, and describes the retained licence inventory.

## vdirsyncer 0.21.0 patch

The Dockerfile applies [vdirsyncer-0.21.0.patch](vdirsyncer-0.21.0.patch) to the installed 0.21.0 wheel and installs [dav_transport.py](dav_transport.py) as `vdirsyncer.storage.bridge_transport`. The patch wires the same transport into CLI and Python CalDAV operations, validates discovery and item links before use, and aborts missing iCloud collection handling before the CLI prompt. The original BSD-3-Clause notice is included verbatim in the image. The patch and transport source are also included under `/opt/bridge/`. [Upstream notice](licenses/vdirsyncer.txt)

## Distribution boundary

The **v0.1.0** release is source-only: build a private image locally from the
pinned commit (see [docs/source-release-v0.1.0.md](docs/source-release-v0.1.0.md)).
The source repository and Dockerfile may be made available independently of any
prebuilt GHCR image. Do **not** make the project's prebuilt GHCR package public
until the following are complete for the exact published image digest:

- Inventory every distributed component and its licence (including base layers and transitive packages).
- Preserve applicable copyright notices and licence texts in the distribution.
- Provide complete corresponding source for GPL and other source-requiring components, including the applicable build/install scripts, in an accessible location alongside the image or via a compliant source offer as applicable. Retain access for as long as required.
- Verify the exact base image digest, upstream versions and corresponding source archives; upstream homepage links alone are not a completed compliance check.
- Review any required notices, source obligations and redistribution restrictions for the full dependency inventory.

The public image is **not yet approved for redistribution**. The source links above are provenance references, not a representation that all binary redistribution requirements have been satisfied. See [GNU GPL FAQ](https://www.gnu.org/licenses/gpl-faq.html).
