# Qualification du package air-gapped Host

## Analyse de l'existant

- Le Host est une application FastAPI/Uvicorn (Python 3.12, DuckDB) dans une
  image Linux/amd64. L'application et ses ressources HTML/JS/CSS sont copiées
  dans l'image. Les dossiers d'enquête et les plugins sont persistés séparément.
- Le Dockerfile installe les dépendances système et Python, compile Shellbags,
  incorpore .NET 10, télécharge les lecteurs, moteurs et règles depuis le manifeste
  forensic avec vérification des sommes de contrôle, et embarque les décodeurs
  d'archives et LibreOffice. Ces étapes nécessitent le réseau **à la construction**,
  pas pendant la lecture d'une preuve.
- L'ancien démarrage documenté effectue un `docker pull`. Exporter l'image est
  nécessaire pour transférer toutes ses couches sur une machine qui n'a pas
  accès au registre ; un Dockerfile ou une archive de code source ne suffit pas.
- L'interface déclenche une vérification GitHub des releases, désactivable
  avec `FIREBLADE_UPDATE_CHECK=off`. La reformulation optionnelle peut appeler
  un service HTTP configuré. Swagger et ReDoc utilisent par défaut des
  ressources externes. Le mode `FIREBLADE_OFFLINE=1` désactive ces fonctionnalités
  et contraint les ressources Web au site local. La configuration connectée
  n'est pas modifiée.
- Le Host et le Driver restent publiés indépendamment par `containers.yml`.
  Un tag de version `vX.Y.Z` crée une GitHub Release via `release.yml` ;
  le package hors ligne est réservé à l'édition Host autonome.

## Architecture et construction

La distribution n'embarque pas de second runtime : les deux conteneurs du
déploiement hors ligne utilisent la **même** image. Le Host est attaché à un
bridge interne, sans route par défaut. Les ports ne sont pas publiables
directement sur un réseau Docker interne ; un relais TCP sans privilège,
sans montage de preuves ou socket Docker et à destination fixe expose
uniquement le port local du Host. Ceci permet le fonctionnement tant avec
le daemon Linux classique qu'avec les daemons rootless récents, sans modifier
la configuration du pare-feu système.

Sur un constructeur connecté, depuis la racine du dépôt :

```bash
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
docker build --platform linux/amd64 -t kogarasu:qualification .
scripts/build_offline_package.sh kogarasu:qualification "$version" artifacts/offline
```

Le générateur vérifie la plateforme et la version de l'image chargée localement,
la tague sans modifier ses couches, puis sauvegarde ses couches et sa configuration
avec `docker save`. L'archive contient :

- `image.tar`, `image-id` (ID de l'image), `version` ;
- `install.sh`, `relay.py`, `README.md`, `LICENSE`, `demo.csv` ;
- `SHA256SUMS` pour vérifier tous les fichiers extraits.

La somme détachée `.tar.gz.sha256` vérifie l'archive avant extraction. Aucun
secret de construction ou identifiant de registre n'est ajouté au package.
Le générateur refuse une archive atteignant 2 Gio, limite par asset GitHub.

## Intégration release

Pour un tag normal, le job `offline` attend le digest produit par le job Host,
télécharge **ce digest** (pas un alias mutable), génère le package, retire
l'image locale de construction, puis exécute la qualification. Si elle échoue,
aucun asset hors ligne n'est publié. Le job attend la GitHub Release du tag
et y joint l'archive et sa somme sans écraser d'asset existant. Ce mécanisme
fonctionne également pour la release créée par dispatch manuel. Les canaux
`edge`, `latest`, Driver et révisions de conteneurs sont inchangés.

## Qualification

```bash
scripts/test_offline_package.sh "artifacts/offline/kogarasu-offline-v$version-linux-amd64.tar.gz"
```

Ce test crée des ressources Docker de nom unique, vérifie le SHA-256, refuse
une altération interne, installe depuis l'archive, vérifie le réseau sans
route par défaut et le port local, contrôle les lecteurs intégrés et les
décodeurs, importe le CSV de démonstration, recherche 20 événements sur 80,
exporte la grille, traite une ruche de référence à l'aide du lecteur Shellbags,
puis recrée l'instance (sans supprimer les volumes) et vérifie la persistance.
Toutes les requêtes d'investigation visent exclusivement la boucle locale,
et le test de connectivité utilise une adresse réservée à la documentation.
L'interface est testée en Chromium par `tests/web/test_browser_offline.py`
avec refus de toute requête externe, création de dossier, import, recherche
et vérification du lien d'aide.

Le test d'intégration est également exécuté sur l'image construite par la
recette Host en CI, en plus des tests de non-régression existants.
La qualification Docker simule une machine déconnectée pour le service
d'analyse ; en exploitation, le poste et le navigateur doivent rester
physiquement isolés conformément aux procédures forensiques.

Guide de l'analyste : [installation et mise à jour hors ligne](../../deploy/offline/README.md).

## Résultat de la qualification locale (7 décembre 2026)

- Linux x86-64, Docker Engine 29.9.2 rootless, image Host 0.16.3 ;
  archive locale de qualification d'environ 437 Mio. Ce n'est pas une release
  publiée. La construction connectée a utilisé le certificat du proxy de
  l'environnement de test uniquement pendant les étapes de build.
- Images et couches locales de construction retirées avant l'installation ;
  vérification SHA-256 et refus de la corruption et des contexts Docker distants,
  puis `docker load` réussi. Host et relais ont démarré sans pull, le Host
  n'avait pas de route par défaut et la connexion vers une adresse de
  documentation non locale a échoué.
- Démo : 80 lignes importées, recherche de 20 lignes, export CSV ;
  ruche Shellbags montée en lecture seule et traitée par le véritable lecteur.
  Tous les outils annoncés et décodeurs étaient présents, les tests d'exécution
  des moteurs, de 7-Zip et de conversion PDF LibreOffice ont réussi.
- Sauvegardes des volumes d'enquête et de plugins vérifiées par SHA-256 ;
  réinstallation réussie avec les données et le marqueur de plugin conservés.
  L'option de test `OFFLINE_TEST_LOW_DISK=1` retire l'ancien conteneur arrêté
  après sauvegarde afin de tenir dans le stockage VFS du daemon de test ;
  le chemin CI standard conserve ce conteneur arrêté.
- Chromium : test de création/import/recherche avec les requêtes externes
  bloquées ; ouverture de l'interface de l'archive réellement installée,
  badge Offline visible, aucune requête externe ni erreur JS observée.
- Tests ciblés de non-régression : 109 réussis, 16 ignorés (prérequis
  optionnels du poste hôte). Les tests de workflows finaux ont réussi (21/21).
  Ce n'est pas une exécution de l'intégralité de la matrice CI.

La qualification s'est déroulée avec la connectivité coupée pour le conteneur
d'analyse (bridge interne) et les appels externes du navigateur bloqués par le
harnais ; la machine cloud de construction elle-même n'a pas été physiquement
déconnectée. La publication réelle des assets et les tests Docker Desktop sur
macOS/Windows restent à effectuer par la CI ou un laboratoire équipé.
