# Qualification des grosses collectes

Le benchmark `scripts.benchmarks.benchmark_collection` utilise les vrais lecteurs, le moteur
et le service Host de Kogarasu sur un **dossier de collecte local**. Il ne fabrique pas les
durées et ne modifie pas les fichiers source. Prévoir une collecte autorisée, un pack de
lecteurs correspondant à la plateforme, et un volume de travail distinct de la collecte.

Depuis la racine du dépôt, dans l'environnement Python du projet :

```sh
PYTHONPATH=src python -m scripts.benchmarks.benchmark_collection \
  --source /evidence/collecte-windows \
  --directory /volume-ssd/qualification-001 \
  --tools /lecteurs-forensic \
  --threads 4 --memory-mb 4096 --cycles 2 \
  --sample-grids 8 --deep-pages --verify-source-hashes \
  --minimum-source-bytes 100000000000
```

Sous PowerShell, définir `$env:PYTHONPATH = "src"` et passer les mêmes arguments à
`python -m scripts.benchmarks.benchmark_collection`. Le dossier de sortie doit être nouveau :
le benchmark refuse d'écraser une campagne précédente ou d'écrire dans la collecte.

## Scénarios et contrôles

- Import réel du dossier (par défaut une grille par fichier ; `--layout artifacts` ou
  `--layout combined` teste également ces organisations dès l'import).
- `--import-only` s'arrête après l'import et la vérification du premier agencement, pour
  isoler le temps d'ouverture initiale dans une comparaison de plusieurs campagnes.
- Alternance répétée des trois organisations, chronométrage du catalogue, des premières
  pages, des retours sur les grilles et de l'ouverture du premier groupe de la grille unique.
- `--deep-pages` ouvre aussi la dernière page des grilles échantillonnées. `--sample-grids 0`
  interroge toutes les grilles ; le défaut de huit sélectionne la plus grosse et des grilles
  réparties dans le dossier.
- Contrôle indépendant de l'inventaire source, des références de lignes (toutes les grilles),
  des identifiants et valeurs d'un échantillon de lignes initiales, médianes et finales par
  rapport aux analyses d'origine. `--verify-source-hashes` vérifie en plus les SHA-256 de tous
  les fichiers avant et après, en dehors de la durée d'import, et produit une empreinte du
  corpus fondée sur les chemins relatifs et ces SHA-256.
- `--minimum-source-bytes 100000000000` refuse toute campagne dont la taille logique totale
  des fichiers réguliers est inférieure à 100 Go. Pour un essai plus petit, supprimer cette
  option. Le rapport distingue aussi l'allocation observée sur les systèmes de fichiers qui
  la fournissent ; les fichiers creux ou compressés ne constituent pas d'eux-mêmes une
  acquisition réelle de 100 Go.
- `--expected-manifest /evidence/manifest.json` vérifie absolument tous les fichiers par rapport
  à un manifeste externe (`[{"path": "chemin/relatif", "bytes": 123, "sha256": "…"}, …]`,
  ou un objet contenant `file_manifest`). Les données sont de nouveau hachées après l'essai.
  Le manifeste ne doit pas faire partie du dossier source si ce n'est pas un fichier de collecte.
- État de chaque lecteur et type de résultat : une collecte qui contient des artefacts non lus
  n'est pas présentée comme une qualification complète des décodeurs. Pour faire échouer la
  qualification en présence d'erreurs de lecteur, ajouter `--fail-on-reader-errors`.

Le fichier `benchmark.json` contient les durées individuelles, médianes, p95, maximums,
temps CPU du processus principal (sans ses lecteurs enfants), consommations mémoire
observées du processus et de ses lecteurs enfants, ainsi que le nombre
de grilles et de lignes. En cas d'échec, il conserve les mesures déjà obtenues et la cause ; les
analyses produites restent dans le dossier de travail pour diagnostic.

Après deux campagnes `--import-only` sur le même dossier natif, vérifier aussi toutes les
valeurs, les identifiants de lignes, les schémas et les dispositions de lecteurs (pas seulement
les totaux) :

```sh
PYTHONPATH=src python -m scripts.benchmarks.compare_collection_imports \
  --before /volume-ssd/run-avant --after /volume-ssd/run-apres \
  --output /volume-ssd/comparaison.json
```

Ce comparateur parcourt les tables d'origine, hache chaque ligne dans l'ordre et signale les
colonnes où une valeur diffère sans publier les valeurs. Il refuse les noms de membres
d'archives transitoires dont la correspondance entre campagnes est ambiguë. Toute différence
est signalée, y compris les champs de métadonnées générés par un lecteur.

## Lire correctement les résultats

- Pour 100 Go de données **déjà en local**, le contrôle d'espace du Host demande au moins
  environ 150 Go de libre sur le volume des analyses et recommande environ 300 Go (davantage
  si nécessaire pour les archives qui se décompressent). Il ne faut pas confondre taille
  physique compressée, taille logique des preuves et taille du stockage de travail.
- Les mesures concernent le service et le moteur, pas le transfert HTTP, la décompression
  préalable du corpus, ni le dessin dans le navigateur. Les premières requêtes ouvrent une
  grille sans handle actif ; le cache du système d'exploitation n'est pas vidé.
- Comparer la même collecte, les mêmes lecteurs, le même nombre de threads, le même budget
  mémoire, les mêmes modes et cycles, sur la même machine. Les autres travaux en cours peuvent
  faire varier les durées et l'espace disponible du volume. La somme des RSS du processus et
  de ses enfants peut compter des pages partagées plusieurs fois.

## Stress de plusieurs Go sans publier de preuves

Le générateur ci-dessous écrit de vrais fichiers CSV déterministes sur disque (six familles,
deux schémas par famille, blocs de lignes répétitifs et donc compressibles). Il ne simule pas
une acquisition Windows, ne crée pas de fichiers creux et ne doit pas remplacer une vraie
qualification des lecteurs. Le manifeste est généré hors du dossier source.

```sh
PYTHONPATH=src python -m scripts.benchmarks.generate_collection \
  --directory /volume-ssd/stress-csv --manifest /volume-ssd/stress-csv.json \
  --files-per-family 16 --rows-per-file 100000 --block-rows 10000 \
  --reserve-bytes 10000000000

PYTHONPATH=src python -m scripts.benchmarks.benchmark_collection \
  --source /volume-ssd/stress-csv --directory /volume-ssd/stress-run \
  --expected-manifest /volume-ssd/stress-csv.json --minimum-source-bytes 4000000000 \
  --threads 4 --memory-mb 1024 --cycles 2 --deep-pages
```

Pour une vraie collecte de 100 Go sur un volume monté en lecture seule, utiliser le premier
exemple et un volume de sortie suffisamment grand. Un montage distant ou un découpage en
plusieurs essais n'annule pas le contrôle d'espace de Kogarasu : des shards importés chacun
dans leur propre dossier ne constituent pas une seule grille de 100 Go qualifiée.

### Corpus public volumineux et manifeste

Une source publique possible à étudier sur une machine dimensionnée est l'[archive de l'image
forensic Windows-on-ARM The TechHive Scenario](https://drive.google.com/file/d/195cj9Rlct60Pa60t6fVzjdqFyBVWSMM5/view)
publiée par Arsenal Recon : les métadonnées de l'hébergeur indiquent **88 662 599 713 octets**
et le SHA-256 `466ef20266d1eceb163dfd3d0bca00666a8cc3499e627fec20665de607995551`.
Il s'agit d'une archive d'image disque, **pas** d'un dossier de collecte prêt à l'import.
La taille logique des fichiers extraits n'a pas été mesurée et cette image n'a pas été
téléchargée dans l'environnement de qualification de 32 Gio. Il ne faut donc pas la présenter
comme un test réussi de 100 Go. Obtenir les données autorisées, vérifier l'empreinte publiée,
puis monter ou extraire les fichiers en lecture seule sur un volume adapté ; ne conserver la
qualification « 100 Go » que si le garde de taille du benchmark la confirme.

Pour créer un manifeste indépendant d'un dossier natif monté (ou utiliser celui du
fournisseur lorsqu'il existe) :

```sh
PYTHONPATH=src python - <<'PY'
from pathlib import Path
import json
from scripts.benchmarks.benchmark_collection import inventory, fingerprints

source = Path('/evidence/collecte-windows').resolve()
manifest = Path('/volume-ssd/collecte-manifest.json')  # hors source, nouveau fichier
snapshot = inventory(source)
hashes = fingerprints(snapshot)
with manifest.open('x', encoding='utf-8') as stream:
    json.dump([
        {'path': Path(p).relative_to(source).as_posix(),
         'bytes': snapshot[p][0], 'sha256': hashes[p]}
        for p in sorted(snapshot)
    ], stream, ensure_ascii=True)
PY
```

Relancer le benchmark avec `--expected-manifest /volume-ssd/collecte-manifest.json` et
`--minimum-source-bytes 100000000000` ; le manifeste, la source et les analyses doivent rester
sur leurs volumes respectifs pendant toute la campagne. Le manifeste ne prouve que l'identité
des fichiers, pas l'origine d'une preuve ni son autorisation de traitement.
