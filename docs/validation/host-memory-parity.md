# Recette mémoire de Kogarasu

La référence fonctionnelle est VolWeb `v3.16.0`, complétée par les usages de `5438b1f0` listés dans le [plan d’intégration](../superpowers/plans/2026-12-15-integration-memoire-volweb.md). Le calcul de cette recette utilise le fork Volatility `2.28.0` au commit `b114a82bea153648c9f9614fdfce78c2a5ee09cc`. Les versions figurent dans [le manifeste mémoire](../../config/memory-toolchain.json).

La [matrice comparative par parcours et famille](host-memory-parity-matrix.md) détaille les preuves, les écarts et les cas qui restent à exécuter.

## Captures de référence

Prendre `linux-sample-1.bin.gz`, `win-10_19041-2025_03.dmp.gz`, `linux.zip`, `symbols_win-10_19041-2025_03.zip` et `SHA256SUMS` dans la version publique `v0.0.1`. Vérifier les quatre fichiers avec les empreintes du manifeste avant de les décompresser, puis placer les images brutes et les répertoires de symboles dans l’arborescence suivante. [Corpus de la Volatility Foundation](https://github.com/volatilityfoundation/volatility3-test-data/releases/tag/v0.0.1)

```text
fixtures/
  linux-sample-1.bin
  win-10_19041-2025_03.dmp
  symbols-linux/linux/
  symbols-windows/windows/
```

Le [script de qualification](../../scripts/recette/qualify_memory_fixtures.py) vérifie le SHA-256 avant calcul, appelle le worker confiné avec le protocole de production, vérifie le SHA-256 du CSV publié et compare les PID triés, doublons compris, à une exécution directe de Volatility. Lancer la recette avec un compte non privilégié sur un noyau compatible Landlock ABI 3 ou supérieur, avec les fichiers accessibles sur un système de fichiers local. Le script enregistre la requête, le journal et les résultats dans un nouveau répertoire privé. Pour exécuter une seule famille, utiliser `--family linux` ou `--family windows`.

```sh
/opt/kogarasu/volweb-worker/bin/python scripts/recette/qualify_memory_fixtures.py \
  --fixtures /chemin/fixtures --output /chemin/recette-memoire
```

| Capture | Noyau et symboles de référence | `PsList` avec le worker confiné |
| --- | --- | --- |
| `linux-sample-1.bin`, 536 870 912 octets | Debian Wheezy `3.2.0-4-amd64`, bannière `3.2.57-3+deb7u2` | 133 PID identiques à l’oracle, empreinte du CSV vérifiée |
| `win-10_19041-2025_03.dmp`, 2 094 154 496 octets | Windows 10 build 19041, `ntkrnlmp.pdb`, GUID `167FE94B5641C005AC3036212A01F8DC`, âge `1` | 120 PID identiques à l’oracle, empreinte du CSV vérifiée |

Les deux exécutions du script en VM ont produit les mêmes octets CSV que l’oracle Kogarasu exécuté séparément. Le SHA-256 du CSV Linux est `d670b224331508ed4d3d9c2234d09345a1833d413c257560df5bdf23f7840630`. Celui du CSV Windows est `fe4161748fb230583d7de87a7ab287af209ba32302a82c2b9f067a5c3ab00291`.

Une seconde analyse dans la même VM a retrouvé les 133 PID Linux et les 120 PID Windows avec `PsTree`. Les empreintes des CSV correspondaient aux manifestes de sortie, et les listes de PID correspondaient aux arborescences de référence Volatility après aplatissement.

Pour tester les routes d’acquisition ZIP et TAR.GZ, le script ci-dessous encapsule la capture Linux vérifiée avec un second membre témoin. Il ouvre un dossier temporaire, sélectionne le membre de capture via l’API Host, compare son SHA-256 à la référence et vérifie la provenance du conteneur. Le dossier temporaire est supprimé à la fin. La recette utilise l’environnement Python du Host avec `httpx` et expose les reçus en JSON sur la sortie standard. [Script de recette des archives](../../scripts/recette/qualify_memory_archives.py)

```sh
PYTHONPATH=src python -m scripts.recette.qualify_memory_archives \
  --fixtures /chemin/fixtures --scratch /chemin/temporaire
```

## Couverture et critères de sortie

- **Confinement** — Dans une VM Debian kernel `6.12.117`, Landlock ABI 6 et seccomp ont permis au worker sous l’UID `10001` de lire la capture autorisée et d’écrire ses résultats. Le contrôle a refusé la lecture d’un dossier voisin, le changement de permissions et l’ouverture de sockets. Le noyau de l’environnement de développement renvoie `ENOSYS` pour Landlock. Le worker y refuse le calcul.
- **Symboles** — Le résolveur Host a téléchargé un ISF Linux dont la bannière correspond exactement à la capture Wheezy. Confronté à un second ISF de même bannière, le worker confiné a sélectionné celui téléchargé et reproduit les 133 PID et le CSV de référence. La sonde a retrouvé le GUID et l’âge du PDB du dump Windows. La conversion locale de PDB et le rejet d’une identité différente sont exercés séparément. Le téléchargement Microsoft de bout en bout reste à qualifier avec un accès HTTPS au CDN officiel, car le proxy du laboratoire refuse cette redirection. Pour un import manuel à partir d’un pack ZIP, extraire le JSON ou l’ISF compressé correspondant avant de le sélectionner dans **Symbols**.
- **Archives et interface** — Les imports réels des GZIP Linux et Windows reproduisent les empreintes des images brutes. Les routes Host ont extrait les 2 094 154 496 octets du GZIP Windows et conservé le lien avec l’archive officielle et le membre sélectionné après réouverture. La publication Host a également importé les CSV réels `PsList` et `PsTree` des deux captures. Le filtre **Contains** sur les noms de processus a retourné 5 lignes pour `kworker` sous Linux et 29 pour `svchost` sous Windows. **Group by** a donné respectivement 114 et 55 groupes. Explore a construit 133 nœuds et 131 liens sous Linux, 120 nœuds et 111 liens sous Windows. Un pivot de chaque graphe a retrouvé sa ligne d’analyse par son identifiant et son chemin enregistrés. Pour ces contrôles de grille, le calcul et la publication ont été exercés séparément. Les tests Chromium utilisent des scénarios synthétiques pour le clavier, les thèmes Qt et les actions d’import et de navigation. [Détail de la recette GZIP](host-memory-parity-matrix.md#captures-et-oracle)
- **Image Host complète** — La révision `033949e5dbcb` a produit l’image locale `sha256:315f72aceadecfc3433e24f4e7d90baac8aae3d197b4d932af93113db1303e3e`. Le test a repris le point d’entrée, le port et les montages cases/plugins du README, avec un tag local. Le PID 1 utilisait l’UID `10001` et le worker détectait Landlock ABI 6 sous le profil seccomp Docker par défaut. Les lecteurs, les décodeurs, .NET et LibreOffice étaient présents. Un dépôt de la capture Linux et de son ISF en HTTP a abouti à `PsList` avec les 133 lignes et le SHA du CSV de référence, une grille native de 133 lignes et le PID 1 relié dans Explore. L’image exportée puis rechargée dans une VM sans accès sortant a calculé `PsList` et `PsTree` sur la capture Windows. Les deux grilles contenaient 120 lignes, le PID 4 renvoyait vers les deux grilles dans Explore, et les deux CSV correspondaient aux empreintes de référence. Le SHA-256 de l’export compressé de 748 250 195 octets est `746ee01700aa7b4ce319dec0485c96595fc8d69de865f1416326b0cadcbceee7`.
- **Paquet air-gap local** — Les scripts de construction et d’essai du dépôt ont passé dans une VM sans accès réseau sortant. L’image de référence a reçu les trois fichiers statiques de `859852b` dans une couche locale, en conservant l’entrée, la commande, les ports et le contrôle de santé de l’image. Le paquet de 702 861 712 octets avait pour SHA-256 `32b80ca9442b6912eaac1b92f84f7f6ecb98eff304f079b54343fa479ae81540`. Le test a contrôlé le SHA-256, le démarrage, le relais isolé, les lecteurs, la conservation d’un dossier au remplacement de l’installation et le rejet d’une archive altérée. Via le relais, Memory a rattaché un fichier de preuve synthétique depuis le montage `/evidence` en lecture seule et reproduit le SHA-256 `ebe3531fa964e507ac22358d972885773de75bddd41da965eb842eec3efdd31e`. Les trois statiques servis ont les mêmes empreintes que dans la révision testée.
- **Parité** — La [matrice](host-memory-parity-matrix.md) distingue les parcours vérifiés des usages qui restent à comparer au serveur VolWeb épinglé. Le catalogue documente cinq entrées hors périmètre du worker. Le parcours Driver dans une image Docker et la recette de charge ont leurs propres critères de validation.

Le journal de la suite air-gap contient son résultat final et le conteneur de test s’est arrêté avec le code `0`. La capture série du processus englobant a été interrompue après ces contrôles, avant son propre marqueur de sortie.

## Symboles réseau Windows et images VMware

Pour analyser une capture Windows avec `NetStat`, ouvrir **Memory → Symbols** dans le dossier de la capture et choisir **Windows**. Importer le fichier ISF du noyau et, dans un second dépôt, l’ISF de `tcpip.pdb` correspondant au pilote `tcpip.sys` présent dans la capture. Chaque ISF doit correspondre au nom de base PDB, au GUID et à l’âge de son module. Le dépôt accepte les fichiers `.json`, `.json.xz`, `.json.gz` et `.json.bz2`. Lancer une nouvelle analyse `NetStat` après les deux imports pour inclure les deux fichiers dans ses symboles de référence. [Dépôt des symboles Host](../../src/fireblade/web/memory_routes.py#L299) · [Résolution du PDB dans NetStat](https://github.com/forensicxlab/volatility3/blob/b114a82bea153648c9f9614fdfce78c2a5ee09cc/volatility3/framework/plugins/windows/netstat.py#L631-L655)

Le test du worker charge les deux ISF synthétiques avec le chargeur Volatility épinglé et les noms de fichiers calculés par Host, dans `symbols/windows/<identifiant>.isf.json`. Il vérifie que le choix d’un ISF noyau préféré préserve le chargement de celui de `tcpip.pdb`. Si le pilote ou ses symboles sont indisponibles pendant une analyse `NetStat`, le résultat indique le prérequis manquant. Un scan terminé sans socket produit une grille vide. `NetScan` peut être lancé séparément avec ses propres tables de structures réseau. La qualification des sockets `NetStat` sur une capture réelle reste à réaliser. [Tests du worker](../../integrations/volweb-worker/tests/test_symbols.py) · [Tables réseau NetScan](https://github.com/forensicxlab/volatility3/blob/b114a82bea153648c9f9614fdfce78c2a5ee09cc/volatility3/framework/plugins/windows/netscan.py#L323-L359)

Le lecteur VMware de Volatility associe une image `.vmem` à un fichier `.vmss` ou `.vmsn` de même nom placé à côté. Il utilise ce fichier pour retrouver les plages d’adresses physiques dans la capture. À ce stade, Host transmet au worker une seule preuve locale sous un nom interne `.data`. Les paires VMware nécessitent une acquisition liée et un passage explicite des deux fichiers vérifiés au worker confiné. Les formats qualifiés dans cette recette sont le dump Windows de référence et l’image brute Linux. [Lecteur VMware épinglé](https://github.com/forensicxlab/volatility3/blob/b114a82bea153648c9f9614fdfce78c2a5ee09cc/volatility3/framework/layers/vmware.py#L183-L255) · [Requête Host au worker](../../src/fireblade/web/memory_jobs.py#L724)

## Import GitHub YARA et restitution hors ligne

La recette envoie deux demandes JSON à `POST /api/cases/{id}/memory/yara-rules/import/github`. Elle importe directement `baz.yar`, puis le sous-arbre `tests/data` du même commit public `7ff39042be5c63682a037e13a75221d59393cf8b`. L’URL `tree/<commit>/<répertoire>` utilise un SHA Git complet de 40 caractères. Host contrôle le commit annoncé par le ZIP et lit uniquement les règles du sous-arbre sélectionné. [Fichier épinglé](https://github.com/VirusTotal/yara/blob/7ff39042be5c63682a037e13a75221d59393cf8b/tests/data/baz.yar) · [Arbre épinglé](https://github.com/VirusTotal/yara/tree/7ff39042be5c63682a037e13a75221d59393cf8b/tests/data)

Exécuter le test dans l’environnement de tests Host avec `yara-python==4.5.4`. Il contacte les hôtes HTTPS publics de GitHub et compile les règles avec le compilateur épinglé via un adaptateur stdin. Le confinement du worker de production relève de la recette dédiée. [Test d’intégration](../../tests/web/test_memory_yara_ioc_routes.py)

```sh
FIREBLADE_TEST_PUBLIC_GITHUB_YARA=1 python -m pytest -q \
  tests/web/test_memory_yara_ioc_routes.py::test_public_github_yara_case_round_trip
```

L’import refuse les redirections et applique un délai HTTP de 8 secondes par opération, ainsi qu’une borne de lecture de 30 secondes contrôlée entre blocs. Le ZIP est limité à 16 Mio, son répertoire à 4 096 entrées et 2 Mio de métadonnées. Le lot accepte au plus 64 fichiers YARA de 256 Kio chacun, avec un plafond de 2 Mio pour les sources décodées et pour le texte combiné. Le catalogue de dossier est limité à 16 Mio. [Contrôles d’import](../../src/fireblade/web/memory_artifacts.py)

Les deux jeux exportés contiennent chacun les 1 440 octets de `baz.yar`. Le SHA-256 commun est `7a33544b8ae3eca15e6fe8e2174b0f6968e46212f9538105ae371e8b5e459dd6`. L’import ZIP signale deux fichiers de test qui échouent à la compilation individuelle. Le paquet portable restaure les deux règles et les deux jeux avec leurs URL, leur commit et leurs révisions. Dans un espace réseau limité à la boucle locale et sans route IPv4, les exports restaurés conservent leur empreinte et un nouvel import GitHub renvoie `503` avec `FIREBLADE_OFFLINE=1`.

## Intégrité et reprise d’une capture

Host vérifie le SHA-256 avant le premier plugin d’une exécution ou reprise. Il compare ensuite l’identité du fichier avant et après chaque calcul et pendant la résolution des symboles. Le worker vérifie cette identité sur le descripteur utilisé pour la règle Landlock. Les tests modifient la capture pendant un calcul ou un échec du fournisseur de symboles. La grille et le candidat PDB restent absents. L’annulation pendant le SHA-256 arrête le run avant la création du worker. [Tests Host](../../tests/web/test_memory_jobs.py) · [Tests des symboles](../../tests/web/test_memory_symbols_auto.py) · [Tests worker](../../integrations/volweb-worker/tests/test_source_identity.py)

Dans un invité Debian `6.12.117` sans réseau, sous l’UID `10001` et Landlock ABI 6, les commandes `run` et `probe` ont produit leur manifeste sur une petite capture synthétique avec l’identité exacte. Une valeur d’inode différente a produit le code `2` et aucun manifeste dans les deux cas. Ce contrôle vérifie la liaison entre l’identité et le fichier autorisé par le noyau invité. [Code du worker](../../integrations/volweb-worker/src/kogarasu_volweb_worker/sandbox.py)

Une capture RAM réelle d’un invité Debian `6.12.117-1` de 256 Mio a fourni un ELF de 285 345 043 octets. Son SHA-256 est `199483586669afecb4ec36ff2af521bdb72116e571a9dcb9a9e65b90a681e19c`. Le probe confiné a terminé avec quatre candidats de bannière. Sur `6740bb9`, le rejeu des quatre séquences vérifiées à partir de cet ELF a permis au résolveur Host de sélectionner l’unique entrée exacte de l’index public. L’ISF téléchargé mesure 2 334 264 octets, SHA-256 `14433e131ad7acd06cbb288c2765f198fa0837c34c8db14bf0eafe2b4e70a566`. Host compare les octets de sa bannière à ceux du candidat avant de relancer le worker. Les probes ambigus incomplets et les ensembles sans candidat unique restent en résolution manuelle. [Résolveur Host](../../src/fireblade/web/memory_symbols.py) · [Tests d’intégration](../../tests/web/test_memory_symbols_auto.py)

Avec cet ISF, `PsList` termine sans ligne sur cette capture. Les PID témoins `1`, `127` et `128` ont été lus dans la VM au moment de l’acquisition et restent absents du CSV. La note CPU de l’ELF indique `CR4=0x751ef0` avec le bit LA57 actif. Pour `init_top_pgt`, le fork Volatility épinglé instancie `LinuxIntel32e`, dont le parcours x86-64 couvre quatre niveaux et 48 bits d’adresse virtuelle. La sélection de l’ISF est vérifiée séparément du calcul `PsList` sur ce mode de paging. [Format de la note CPU QEMU](https://gitlab.com/qemu-project/qemu/-/blob/v10.0.13/target/i386/arch_dump.c) · [Choix de couche Linux Volatility](https://github.com/forensicxlab/volatility3/blob/b114a82bea153648c9f9614fdfce78c2a5ee09cc/volatility3/framework/automagic/linux.py) · [Couche Intel Volatility](https://github.com/forensicxlab/volatility3/blob/b114a82bea153648c9f9614fdfce78c2a5ee09cc/volatility3/framework/layers/intel.py)

Deux tests injectent un manque d’espace pendant la copie du CSV et après le reçu de collection. Le run passe à `interrupted`, conserve le manifeste et reprend la même tentative après redémarrage. Une seule grille est publiée. Pour ZIP, TAR et TAR.GZ, Host vérifie l’espace au préalable avec la taille déclarée. Pour GZIP simple, Host vérifie chaque bloc et tient compte du fait que le champ ISIZE revient à zéro tous les 4 Gio. Une déconnexion du POST direct interrompt la vérification ou la copie avant publication. [Tests de reprise](../../tests/web/test_memory_jobs.py) · [Tests des formats](../../tests/web/test_memory_archives.py) · [Test HTTP](../../tests/web/test_memory_archive_routes.py)

Le paquet portable restaure aussi une grille dont le reçu et le CSV sont déjà durables quand la publication est interrompue avant son inscription dans le dossier. Le test exerce un dossier qui possède déjà une autre grille du même run. Il récupère les deux grilles et conserve les fichiers du dossier exporté octet pour octet. Si un run est transporté en pause après un premier plugin, la reprise utilise une nouvelle tentative adaptée aux chemins restaurés. La recette réalise un second export et un second import avec les deux grilles accessibles. [Tests des jobs et des grilles](../../tests/web/test_memory_jobs.py) · [Tests du paquet portable](../../tests/core/test_memory_case_package.py)

## Statistiques de preuve et chronologie combinée

**Plugin statistics** affiche le résultat actif le plus récent par plugin, les catégories, les quatre états et le nombre de lignes. Host relit les reçus du dossier sans charger le moteur ou la capture brute. **Include Timeline** programme les plugins sélectionnés puis Timeliner dans la même exécution. Timeliner utilise ses sources compatibles par défaut et **Open in Timeline** ouvre ses propres résultats dans la vue native. Le test de l’API vérifie aussi la répétition de la demande par identifiant. [Tests des statistiques](../../tests/web/test_memory_statistics.py) · [Tests d’exécution](../../tests/web/test_memory_jobs.py) · [Tests Chromium](../../tests/web/test_browser_memory_workflow.py)

**Edit image label** permet de nommer une preuve dans le dossier tout en conservant son nom d’acquisition visible, son identifiant et son SHA-256. Le libellé se conserve après réacquisition des mêmes octets et restauration du paquet, y compris quand le paquet contient seulement les métadonnées. Le test Chromium change puis efface le libellé via l’API Host et vérifie les trois champs d’identité. [Tests de stockage](../../tests/web/test_memory_sources.py) · [Test Chromium du libellé](../../tests/web/test_browser_memory_indicators.py)

## Suites Host et critères de charge

Les suites ciblées ont donné 199 tests Host réussis et 2 ignorés avant le correctif final de résolution Linux, puis 47 tests de symboles et d’exécution mémoire réussis avec ce correctif. Les 64 tests du worker sont passés avec le fork Volatility épinglé. Sur `6740bb9`, la suite Chromium Mémoire a donné 32 tests réussis et un délai d’attente dépassé lors de l’ouverture de la chronologie. Les deux variantes du scénario ont passé au rejeu ciblé avec Chromium système. [Tests Host](../../tests/web) · [Tests worker](../../integrations/volweb-worker/tests)

La suite générale Host lancée pendant l’intégration a donné 3 820 tests réussis, 295 ignorés et cinq échecs. Les quatre tests Playwright concernés passent avec Chromium système. Le test de rejeu volumineux rencontre la même garde d’espace sur la révision de référence `11bda06`. Il passe en contrôlant la mesure d’espace, avec les lectures et les empreintes réelles. [Configuration CI](../../.github/workflows/host.yml) · [Test de rejeu](../../tests/test_large_replay.py)

Le scénario de référence à 8 Gio demande un volume capable de stocker la copie entière. Host vérifie la capacité à partir de la taille logique et écrit tous les octets en calculant le SHA-256. Les essais avec un volume invité de 7 Gio ne remplissent pas ce seuil de capacité. [Stockage Host](../../src/fireblade/web/memory_sources.py) · [Critères de charge du plan](../superpowers/plans/2026-12-15-integration-memoire-volweb.md#critères-de-livraison)

Le diagnostic d’amorçage natif compare `033949e` et `862a68a` dans la même capsule Python `3.12.16`, avec les dépendances extraites de l’image complète, l’entrée et la commande Docker d’origine, un réseau coupé et aucun port publié. `/health` retourne `200` après 9,48 s et 9,49 s respectivement. Le SHA-256 du rapport est `c424f7c7eace68173401357e3957d73616a48281a74a4a8d7702f3b0c82408f3`. Ces durées concernent le démarrage natif dans la capsule de diagnostic. [Entrypoint Host](../../deploy/host/docker-entrypoint.sh) · [Image Host](../../Dockerfile)
