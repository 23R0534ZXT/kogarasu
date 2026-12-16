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

## Couverture et critères de sortie

- **Confinement** — Dans une VM Debian kernel `6.12.117`, Landlock ABI 6 et seccomp ont permis au worker sous l’UID `10001` de lire la capture autorisée et d’écrire ses résultats. Le contrôle a refusé la lecture d’un dossier voisin, le changement de permissions et l’ouverture de sockets. Le noyau de l’environnement de développement renvoie `ENOSYS` pour Landlock. Le worker y refuse le calcul.
- **Symboles** — Le résolveur Host a téléchargé un ISF Linux dont la bannière correspond exactement à la capture Wheezy. Confronté à un second ISF de même bannière, le worker confiné a sélectionné celui téléchargé et reproduit les 133 PID et le CSV de référence. La sonde a retrouvé le GUID et l’âge du PDB du dump Windows. La conversion locale de PDB et le rejet d’une identité différente sont exercés séparément. Le téléchargement Microsoft de bout en bout reste à qualifier avec un accès HTTPS au CDN officiel, car le proxy du laboratoire refuse cette redirection. Pour un import manuel à partir d’un pack ZIP, extraire le JSON ou l’ISF compressé correspondant avant de le sélectionner dans **Symbols**.
- **Archives et interface** — L’import réel du GZIP Linux a reproduit l’empreinte de l’image brute. La publication Host a également importé les CSV réels `PsList` et `PsTree` des deux captures. Le filtre **Contains** sur les noms de processus a retourné 5 lignes pour `kworker` sous Linux et 29 pour `svchost` sous Windows. **Group by** a donné respectivement 114 et 55 groupes. Explore a construit 133 nœuds et 131 liens sous Linux, 120 nœuds et 111 liens sous Windows. Un pivot de chaque graphe a retrouvé sa ligne d’analyse par son identifiant et son chemin enregistrés. Pour ces contrôles, le calcul et la publication ont été exercés séparément. Les tests Chromium utilisent des scénarios synthétiques pour le clavier, les thèmes Qt et les actions d’import et de navigation.
- **Image Host complète** — La révision `033949e5dbcb` a produit l’image locale `sha256:315f72aceadecfc3433e24f4e7d90baac8aae3d197b4d932af93113db1303e3e`. Le test a repris le point d’entrée, le port et les montages cases/plugins du README, avec un tag local. Le PID 1 utilisait l’UID `10001` et le worker détectait Landlock ABI 6 sous le profil seccomp Docker par défaut. Les lecteurs, les décodeurs, .NET et LibreOffice étaient présents. Un dépôt de la capture Linux et de son ISF en HTTP a abouti à `PsList` avec les 133 lignes et le SHA du CSV de référence, une grille native de 133 lignes et le PID 1 relié dans Explore. L’image exportée puis rechargée dans une VM sans accès sortant a calculé `PsList` et `PsTree` sur la capture Windows. Les deux grilles contenaient 120 lignes, le PID 4 renvoyait vers les deux grilles dans Explore, et les deux CSV correspondaient aux empreintes de référence. Le SHA-256 de l’export compressé de 748 250 195 octets est `746ee01700aa7b4ce319dec0485c96595fc8d69de865f1416326b0cadcbceee7`.
- **Paquet air-gap local** — Les scripts de construction et d’essai du dépôt ont passé dans une VM sans accès réseau sortant. L’image de référence a reçu les trois fichiers statiques de `859852b` dans une couche locale, en conservant l’entrée, la commande, les ports et le contrôle de santé de l’image. Le paquet de 702 861 712 octets avait pour SHA-256 `32b80ca9442b6912eaac1b92f84f7f6ecb98eff304f079b54343fa479ae81540`. Le test a contrôlé le SHA-256, le démarrage, le relais isolé, les lecteurs, la conservation d’un dossier au remplacement de l’installation et le rejet d’une archive altérée. Via le relais, Memory a rattaché un fichier de preuve synthétique depuis le montage `/evidence` en lecture seule et reproduit le SHA-256 `ebe3531fa964e507ac22358d972885773de75bddd41da965eb842eec3efdd31e`. Les trois statiques servis ont les mêmes empreintes que dans la révision testée.
- **Parité** — La [matrice](host-memory-parity-matrix.md) distingue les parcours vérifiés des usages qui restent à comparer au serveur VolWeb épinglé. Le catalogue documente cinq entrées hors périmètre du worker. Le parcours Driver dans une image Docker et la recette de charge ont leurs propres critères de validation.

Le journal de la suite air-gap contient son résultat final et le conteneur de test s’est arrêté avec le code `0`. La capture série du processus englobant a été interrompue après ces contrôles, avant son propre marqueur de sortie.
