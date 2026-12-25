# Kogarasu Host — installation hors ligne / air-gapped

Ce package autonome **de l'application Host** contient l'image Linux/amd64 complète
(Python, dépendances Python, DuckDB, .NET 10, worker mémoire, lecteurs intégrés, Shellbags, Hayabusa
4.3.1 et règles, Chainsaw et règles natives, décodeurs d'archives, LibreOffice,
ressources Web), le script d'installation, ce guide, les notices et un CSV de démonstration.
Les règles et lecteurs correspondent à la version de l'image, sans téléchargement
à l'exécution. Les licences et sources redistribuées par les lecteurs restent
dans leurs répertoires dans l'image.

## Licences et sources du worker mémoire

La licence GNU AGPL v3 de Kogarasu (`LICENSE`), la notice MIT antérieure
(`licenses/Kogarasu-MIT.txt`) et le registre des composants tiers
(`licenses/THIRD_PARTY.md`) sont disponibles dans le paquet extrait et vérifiés
par `SHA256SUMS`. Ces fichiers se trouvent aussi sous `/app` dans l'image Host.
L'archive des sources correspondantes est disponible sur la [page de la version](https://github.com/23R0534ZXT/kogarasu/releases)
indiquée dans le fichier `version` du paquet.

L'image contient les sources et licences du worker mémoire dans
`/opt/kogarasu/volweb-worker/upstream/`. Les archives livrées sont
`volweb_stable-<commit>.tar.gz`, `volweb_main-<commit>.tar.gz`,
`volatility-<commit>.tar.gz` et `kogarasu-volweb-worker.tar.gz`. Le fichier
`memory-toolchain.json` du même répertoire précise les révisions et SHA-256
des trois archives amont. Les textes amont sont aussi présents sous les noms
`volweb_stable-LICENSE.txt`, `volweb_main-LICENSE.txt` et `volatility-LICENSE.txt`.
L'archive du worker contient sa licence, sa notice et les modifications livrées.

## Prérequis et périmètre

- Poste Linux x86-64 (Ubuntu/Debian ou autre distribution compatible Docker), Docker
  Engine local opérationnel (version 28 ou ultérieure : publication en loopback
  et connexion du relais à deux réseaux), Bash, GNU coreutils (`sha256sum`), tar/gzip,
  navigateur récent déjà installé. Le compte doit pouvoir utiliser le daemon Docker.
  Aucun accès à un registre, Python hôte, Compose, .NET hôte ou accès administrateur
  supplémentaire n'est requis par le script une fois Docker installé.
- Docker Engine et le navigateur sont des **prérequis système**, pas des composants
  à installer par ce package. Si le poste est vierge, approvisionner au préalable
  leurs installateurs et dépendances système compatibles avec l'OS via le circuit
  de transfert approuvé, puis installer et tester Docker hors ligne.
- Windows x86-64 avec Docker Desktop en mode conteneurs Linux et un environnement
  Bash GNU (par exemple WSL2 avec l'intégration Docker), ou macOS Intel avec Docker
  Desktop et outils GNU, peuvent exécuter la même image. Le script et le test
  d'intégration ciblent Linux x86-64 ; Docker Desktop n'est pas qualifié par ce test.
  ARM64 et l'émulation AMD64 sur ARM ne sont pas pris en charge par ce package.
- Recommandation : 4 cœurs, 8 Gio de RAM minimum pour une petite investigation
  (davantage pour les grandes collectes), 20 Gio libres pour l'archive, son
  extraction et l'image, **en plus** de l'espace des preuves, bases, exports
  et sauvegardes. Adapter aux volumes de données.
- Le package est destiné à un seul analyste sur le poste. Il ne contient ni le
  Driver multi-conteneurs ni l'ancienne édition Desktop Windows. Il n'installe
  pas de modèle d'IA : la reformulation connectée est désactivée.

## 1. Télécharger et contrôler (poste de transfert connecté)

Suivre les liens de téléchargement dans les notes de la release GitHub choisie.
Le nom du paquet peut inclure une révision, par exemple `v0.16.6-r1` pour un
correctif de `v0.16.6`. Télécharger les deux fichiers pour la même révision :

- `kogarasu-offline-v<VERSION_DU_PAQUET>-linux-amd64.tar.gz`
- `kogarasu-offline-v<VERSION_DU_PAQUET>-linux-amd64.tar.gz.sha256`

Les conserver côte à côte. Comparer le SHA-256 au fichier obtenu de la release
via un canal de confiance. Exemple Bash (remplacer la version) :

```bash
package_version=0.16.6-r3  # reprendre la version exacte du fichier téléchargé
archive="kogarasu-offline-v$package_version-linux-amd64.tar.gz"
sha256sum --check --strict "$archive.sha256"
```

Le résultat doit être `OK`. En cas d'erreur, **ne pas extraire ni exécuter**.
Le SHA-256 contrôle l'intégrité des octets, pas l'identité de l'éditeur :
protéger le fichier de somme de contrôle et appliquer la politique de validation
des logiciels de l'organisation. Transférer les deux fichiers sur support autorisé
et contrôler à nouveau le SHA-256 sur le poste isolé, avant extraction.

## 2. Installer et démarrer (poste isolé)

Sur le poste déconnecté, depuis le dossier des assets :

```bash
package_version=0.16.6-r3  # reprendre la version exacte du fichier téléchargé
archive="kogarasu-offline-v$package_version-linux-amd64.tar.gz"
sha256sum --check --strict "$archive.sha256" &&
tar -xzf "$archive" &&
cd "${archive%.tar.gz}" &&
bash install.sh
```

L’application affiche sa version de base. Pour identifier le paquet exact
installé, conserver son nom complet et son fichier SHA-256 avec les notes de
mise à jour.

Si nécessaire, exécuter la dernière commande avec `sudo bash install.sh` sur
un Docker Engine qui nécessite les privilèges ; utiliser ensuite le même daemon
pour l'exploitation. Le script revérifie les fichiers internes, charge l'image
avec `docker load`, contrôle ID et plateforme, crée un réseau bridge interne
Docker et lance l'image locale avec `--pull=never`. Un second conteneur de relais,
issu de la même image, publie l'interface sur la boucle locale. Le résultat attendu est
`Kogarasu <version> (offline) is ready`.
Si le port 8080 est occupé, choisir `bash install.sh --port 8765`.
Une instance indépendante peut être créée avec `--name <nom>`, en choisissant
un port distinct. Le script refuse d'écraser un conteneur existant ou d'utiliser un daemon Docker distant.

Ouvrir **http://127.0.0.1:8080** (ou le port choisi) dans le navigateur.
Le bandeau de version indique `Offline`. Vérifier
`http://127.0.0.1:8080/health` : `status: ok`, la version attendue,
`offline: true`, `update.disabled: true`.

Créer un dossier d'enquête, importer `demo.csv` via **Import evidence → Import a
file**, vérifier 80 lignes, rechercher `Interactive logon` (20 lignes) et exporter
la grille. Cette démonstration ne nécessite aucun autre fichier.
Les preuves locales peuvent être importées par le navigateur. Pour les images disque
ou collectes accessibles par chemin local, lancer dès la première installation
`bash install.sh --evidence /chemin/vers/preuves` : le dossier est visible sous
`/evidence` dans le conteneur, en lecture seule. Choisir un chemin lisible par le
service (UID 10001 dans le conteneur).
En production, copier les preuves selon les procédures de chaîne de conservation.

Pour proposer une deuxième partition ou un disque externe dans **Destination**,
monter le disque et créer un dossier d'import accessible en écriture au service
(UID 10001). Ajouter ce dossier au démarrage du conteneur offline.

~~~bash
bash install.sh --destination Invest /mnt/invest/kogarasu-imports
~~~

Choisir **Invest** avant de sélectionner un fichier ou un dossier. Les résultats
restent associés au dossier d'enquête ouvert. Conserver les mêmes options
`--destination` lors d'une mise à jour et sauvegarder également ces répertoires.

### Isolation et fonctionnement

Le service d'analyse possède **uniquement** une interface sur le réseau dédié
interne, sans route par défaut vers Internet. Docker ne peut pas publier un port
depuis ce réseau seul ; le conteneur `kogarasu-offline-relay` relie l'interface
de boucle locale au service par deux réseaux dédiés. Ce relais TCP, non privilégié,
en lecture seule et sans aucun volume de données, ne transfère les octets qu'au
service Host désigné ; il ne s'agit pas d'un proxy Internet. La publication
est limitée à `127.0.0.1`, les paramètres de proxy sont neutralisés et aucun
DNS externe n'est configuré. Le relais dispose d'une interface bridge standard
pour la publication locale mais ne contacte aucun service Internet.
Ne connecter aucun autre conteneur ni réseau au service. Ne pas monter la socket
Docker ni exposer le port sur le réseau. Le mode `FIREBLADE_OFFLINE=1` bloque la
vérification de mise à jour et la reformulation via un service d'inférence, neutralise
le lien d'aide vers GitHub et désactive les pages interactives Swagger/ReDoc qui
utilisent des CDN (le schéma JSON OpenAPI local reste accessible).
La politique de contenu du navigateur cantonne les ressources et connexions de
l'application au site local. L'isolation Docker est une défense complémentaire,
pas un remplacement de la déconnexion physique ni du durcissement du poste, du
navigateur ou du moteur Docker. Les liens volontairement ouverts dans d'autres
applications et les logiciels tiers du poste restent sous contrôle de l'analyste.

Le script n'utilise ni `docker pull`, ni `docker build`, ni gestionnaire de paquets,
ni registre. Les outils intégrés sont chargés depuis l'image. Les mises à jour des
règles et outils sont distribuées avec une nouvelle version du package.

```bash
docker logs kogarasu-offline
docker logs kogarasu-offline-relay
docker stop kogarasu-offline-relay kogarasu-offline
docker start kogarasu-offline kogarasu-offline-relay
docker network inspect kogarasu-offline-network
```

Les affaires sont stockées dans le volume Docker `kogarasu-offline-cases` et
les profils/extensions/paramètres dans `kogarasu-offline-plugins`. Ces volumes
survivent à l'arrêt et au remplacement du conteneur. Ne jamais les supprimer
ou utiliser `docker system prune --volumes` sur un poste d'enquête.
La procédure ne modifie pas une installation Host connectée existante.

## 3. Mise à jour hors ligne

1. Examiner les notes de release et télécharger/transférer/vérifier la **nouvelle**
   archive et son SHA-256 selon les étapes 1 et 2. Extraire dans un nouveau dossier.
2. Arrêter l'ancienne instance. Effectuer une sauvegarde complète des deux volumes
   sur un emplacement approuvé, avec l'ancienne image déjà locale ; ne pas faire
   cette opération alors que Kogarasu écrit. Exemple (adapter le nom, privilégier
   un support sécurisé avec accès restreint) :

   ```bash
   docker stop kogarasu-offline-relay kogarasu-offline
   old_image=$(docker inspect -f '{{.Image}}' kogarasu-offline)
   umask 077
   mkdir "$PWD/kogarasu-backup"  # choisir un dossier neuf à chaque sauvegarde
   docker run --rm --network none --pull=never --user 0 --entrypoint tar \
     -v kogarasu-offline-cases:/backup:ro "$old_image" \
     -C /backup -cf - . > "$PWD/kogarasu-backup/cases.tar"
   docker run --rm --network none --pull=never --user 0 --entrypoint tar \
     -v kogarasu-offline-plugins:/backup:ro "$old_image" \
     -C /backup -cf - . > "$PWD/kogarasu-backup/plugins.tar"
   (cd kogarasu-backup && sha256sum cases.tar plugins.tar > SHA256SUMS &&
     sha256sum -c SHA256SUMS && tar -tf cases.tar >/dev/null && tar -tf plugins.tar >/dev/null)
   ```

3. Conserver l'ancien conteneur et l'image (choisir un nom de réserve unique) :

   ```bash
   docker rm kogarasu-offline-relay  # relais sans données
   docker rename kogarasu-offline kogarasu-offline-previous
   cd /chemin/vers/nouveau-package
   bash install.sh  # mêmes --name, --port, --evidence et --destination qu'auparavant
   ```

   Le nouveau conteneur réutilise les volumes nommés de l'ancienne instance.
   Ne jamais démarrer les deux versions du conteneur d'analyse simultanément.
4. Vérifier `/health`, ouvrir les dossiers, contrôler les analyses, les profils,
   un import et un export. Conserver sauvegarde et ancien package selon la
   politique du laboratoire. Après validation, supprimer seulement l'ancien
   conteneur avec `docker rm kogarasu-offline-previous` (sans supprimer de volume).

En cas d'échec, ne pas redémarrer l'ancienne version sur des données potentiellement
migrées par la nouvelle. Pour revenir à l'ancienne version sur une copie des
sauvegardes, utiliser des noms de volumes **neufs** et conserver les volumes d'origine :

```bash
(
set -e
containers=$(docker container ls --all --format '{{.Names}}')
for container in kogarasu-offline-relay kogarasu-offline; do
    if grep -Fxq -- "$container" <<< "$containers"; then
        docker stop "$container"
    fi
done
cd /chemin/vers/kogarasu-backup
sha256sum --check SHA256SUMS
old_image=$(docker inspect -f '{{.Image}}' kogarasu-offline-previous)
rollback=kogarasu-offline-rollback   # choisir un nom jamais utilisé
for kind in cases plugins; do
    docker volume inspect "$rollback-$kind" >/dev/null 2>&1 &&
      { echo "Volume déjà existant : choisir un autre nom"; exit 1; }
done
for kind in cases plugins; do
    docker volume create "$rollback-$kind"
    docker run --rm -i --network none --pull=never --user 0 --entrypoint tar \
      -v "$rollback-$kind:/backup" "$old_image" -C /backup --numeric-owner -xf - < "$kind.tar"
done
cd /chemin/vers/ancien-package
bash install.sh --name "$rollback" --port 8080
)
```

Exécuter la dernière commande avec l'ancien package vérifié et les options
d'origine (`--evidence` le cas échéant). Vérifier soigneusement les dossiers
et sauvegardes avant de reprendre le travail.

## Dépannage

- Somme incorrecte : recopier les assets depuis une source approuvée.
- Docker indisponible : vérifier `docker info` et les droits du daemon local.
- Réseau incompatible : le script refuse tout réseau homonyme non dédié ou déjà utilisé.
  Ne pas modifier un réseau d'une autre application ; choisir un autre nom.
- Service non prêt : lire les logs et `/health`. Le script conserve les conteneurs
  et les volumes pour diagnostic. Ne pas effacer les preuves.
