# Notices des composants tiers

Le code de Kogarasu (Fireblade) est distribué sous la licence GNU AGPL v3 à
partir de la version 0.17.10. Le fichier `LICENSE` contient le texte complet.
Copyright © 2026 Maxime Maurin. La notice MIT des versions antérieures est
conservée dans `Kogarasu-MIT.txt`.

Le fichier Windows intègre aussi des composants dont les licences restent distinctes : Python, DuckDB, PySide6 Essentials, Shiboken6, Qt, openpyxl, xlrd, et-xmlfile et le chargeur PyInstaller. La construction collecte les notices fournies dans les distributions installées, la licence Python et les métadonnées de version. Le menu Aide → Licences les affiche dans le programme.

Les bibliothèques nécessaires du runtime Microsoft Visual C++ sont aussi intégrées au binaire Windows. Elles restent soumises aux [conditions de redistribution de Microsoft](https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files).

Les roues PySide6 Essentials et Shiboken6 déclarent : `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`. Les textes correspondants et l’exception Qt sont conservés dans `qt/`, à partir du dépôt officiel :

https://github.com/pyside/pyside-setup/tree/dev/LICENSES

Sources et documentation :

- Python : https://www.python.org/downloads/source/
- DuckDB : https://github.com/duckdb/duckdb
- PySide / Shiboken : https://code.qt.io/cgit/pyside/pyside-setup.git/
- Qt : https://code.qt.io/
- xlrd : https://github.com/python-excel/xlrd (licence BSD)
- openpyxl : https://openpyxl.readthedocs.io/
- python-docx (Host, licence MIT) : https://github.com/python-openxml/python-docx
- pyzipper (Host, ZIP AES, licence MIT) : https://github.com/danifus/pyzipper
- PyCryptodomex (Host, dépendance de pyzipper, domaine public et BSD) : https://www.pycryptodome.org/
- et-xmlfile : https://et-xmlfile.readthedocs.io/
- PyInstaller : https://pyinstaller.org/en/stable/license.html
- idna : https://github.com/kjd/idna (BSD-3-Clause, noms de domaine IDNA/UTS #46 sans requête réseau)

La structure du dépôt, les dépendances épinglées et la procédure de construction permettent de reconstruire Fireblade et de modifier les composants utilisés. Voir docs/development/CONTRIBUER.md et scripts/windows/build.py. Le fichier MIT du projet n’a pas vocation à remplacer les licences des dépendances.

Le catalogue des noms de colonnes et types de formats s’appuie sur les déclarations publiques de TLEFilePlugins. Sa notice MIT est conservée dans `TLEFilePlugins-MIT.txt`. La provenance et les limites du catalogue sont décrites dans `docs/development/PLUGINS.md` ; les parseurs C# amont et composants DevExpress ne sont pas embarqués. Le helper de compatibilité est notre propre code C# ; le runtime .NET autonome, sous licence MIT avec notices tierces, est collecté depuis les paquets NuGet lors du build. NumPy est distribué sous BSD-3-Clause avec ses notices ; les licences effectives sont intégrées dans Aide → Licences.

## Pack forensic intégré

Le pack de construction `config/forensic-toolchain.json` fixe les révisions des 13 parseurs EZ Tools et les empreintes des archives Hayabusa 4.3.1 (binaire et sources). Les 70 plugins de registre MIT de RegistryPlugins sont également construits à une révision épinglée pour RECmd. Les parseurs sont construits depuis les projets MIT d’Eric Zimmerman, sans interface propriétaire DevExpress. Lors de la construction, les démarrages Exceptionless sont remplacés par une désactivation de la télémétrie ; le nombre de modifications est enregistré par moteur dans le manifeste du pack. Leurs licences, déclarations des dépendances NuGet et notices du runtime .NET sont copiées dans les ressources légales.

Hayabusa reste un programme séparé, exécuté par sous-processus. Son texte de licence est extrait de l’archive de sources et inclus dans les notices. Les sources correspondant au tag livré sont embarquées dans `forensic-tools/Hayabusa-source.zip`, exportables par le bouton de l’onglet Collecte. Les règles restent distribuées avec leur archive officielle, sans modification automatique à l’exécution. Les empreintes et les liens de sources sont conservés dans les notices et le manifeste du pack.

Le petit EVTX de qualification est un échantillon public DeepBlueCLI distribué dans `Yamato-Security/hayabusa-sample-evtx`, référencé par blob et SHA-256. Il est exclusivement utilisé pour vérifier EvtxECmd et Hayabusa dans l’EXE ; ce n’est pas une donnée utilisateur.

## Lecture de disques (développement 0.2)

La lecture seule des images et partitions utilise Dissect Target et les bibliothèques
Dissect associées (NTFS, FAT, ext, volume, evidence, hypervisor, database, eventlog,
regf), ainsi que flow.record, defusedxml, structlog et msgpack. Les composants Dissect
et flow.record sont sous **AGPL-3.0-or-later** ; leur licence reste distincte de
celle des fichiers propres à Fireblade. Les versions sont
épinglées dans requirements/runtime.txt. Les notices des distributions installées
sont collectées par scripts/windows/bundle.py et intégrées au menu Aide → Licences.
Sources : https://github.com/fox-it/dissect.target et https://github.com/fox-it.
Les images QCOW2 compressées avec Zstandard utilisent aussi
[backports.zstd](https://pypi.org/project/backports.zstd/) (PSF-2.0) sur
Python 3.11–3.13. Les notices de sa roue sont collectées avec les autres composants.

### Deleted file recovery in the Host image

The Host invokes The Sleuth Kit as separate read-only `fls`, `icat` and `mmls`
commands supplied by Debian's `sleuthkit` and `libtsk` packages. Their code includes
CPL-1.0, IBM-PL-1.0 and component-specific licences; the complete Debian copyright
and licence notices remain at `/usr/share/doc/sleuthkit/copyright` and the installed
`libtsk` package's copyright file. The corresponding source is available from the
Debian source package `sleuthkit` for the image's Debian release and from
[The Sleuth Kit upstream](https://github.com/sleuthkit/sleuthkit).
EWF decoding uses the existing Dissect components described above. The bounded
PNG/JPEG/PDF signature carver is Kogarasu code under the repository licence.

### Chainsaw in the Host image

The separate Chainsaw 2.18.1 command and its native Windows event rules are distributed
under GPL-3.0. The image includes the upstream licence and corresponding source at
`/opt/fireblade/tools/Chainsaw/LICENCE` and `/opt/fireblade/tools/Chainsaw/source.tar.gz`.
The release manifest records SHA-256 digests of both upstream distributions.
[Upstream source](https://github.com/WithSecureOpenSource/chainsaw/tree/a9501263afe05c6ecc7bb9d04e492f9492dfadb4)

Read-only BitLocker volumes use [Dissect FVE 4.6](https://github.com/fox-it/dissect.fve/tree/4.6)
(AGPL-3.0-or-later) and [PyCryptodome](https://www.pycryptodome.org/) (BSD-2-Clause, Unlicense and MIT).

### Extended archive decoders (Host 0.16.3-r5)

The Linux Host invokes independent upstream commands via bounded stdout pipes. The
7-Zip 26.06 `7zz` executable is distributed with its LGPL/BSD/unRAR-restriction
notice and matching upstream source archive at `/opt/fireblade/archive-tools/`.
The age 1.4.0 command and `age-plugin-batchpass` are BSD-licensed; their upstream
license is included in the same directory. Binary and source release SHA-256
values are pinned in `scripts/install_archive_tools.py`. GnuPG and OpenSSL are
provided by the Debian runtime packages with their distro license notices.

- 7-Zip: https://github.com/ip7z/7zip/releases/tag/26.06
- age: https://github.com/FiloSottile/age/releases/tag/v1.4.0

The password-protected RAR fixtures in `tests/fixtures/rar/` are the upstream
rarfile test corpus, distributed under ISC with its own copyright notice. These
are public synthetic fixture archives, not analyst evidence.

### Memory worker in the Host image

The separate memory worker uses the pinned forensicxlab Volatility 3 fork under VSL 1.0
and catalogues from VolWeb under GPL-3.0.
`config/memory-toolchain.json` records upstream revisions and SHA-256 digests. The build
keeps their source archives and licences, plus the corresponding worker source, under
`/opt/kogarasu/volweb-worker/upstream`. [Volatility fork](https://github.com/forensicxlab/volatility3) · [VolWeb](https://github.com/k1nd0ne/VolWeb) · [Worker notice](../integrations/volweb-worker/NOTICE)
