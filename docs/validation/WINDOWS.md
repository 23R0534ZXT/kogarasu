# Validation Windows

Le workflow manuel `.github/workflows/windows.yml` qualifie **la révision actuellement
checkoutée**, sans publier de release. Le Desktop est gelé depuis la version 0.7.9 ;
la qualification des sources présentes dans ce dépôt ne constitue pas une
requalification du binaire historique 0.7.9. Pour reproduire celui-ci, utiliser
le tag correspondant et ses dépendances d'époque.

## Sources

Le job de tests installe `requirements/development.txt`, qui reprend les
contrats de dépendances Desktop, Host et Driver. Il utilise Qt natif (`windows`,
pas `offscreen`) et produit un rapport JUnit. Python 3.12 x64 est utilisé par
défaut ; l'option `full_validation` ajoute les versions 3.11 et 3.13 et installe
Chromium pour les tests Playwright. Les skips restent visibles dans le rapport :
un test ignoré, notamment s'il dépend d'un environnement Linux, ne qualifie pas
la fonctionnalité correspondante.

## Distribution autonome (dossier onedir)

`scripts/windows/build.py` construit un dossier PyInstaller `onedir` pour AMD64
(x86-64), avec `Fireblade.exe` et son répertoire `_internal`.
`scripts/windows/verify.py` :

1. Vérifie l'architecture PE et les ressources de version par rapport à la version
   de la source ; inventorie les fichiers du dossier avec taille et SHA-256.
2. Copie le dossier **entier** dans un emplacement temporaire contenant espaces
   et accents, puis compare les octets à l'inventaire.
3. Retire les chemins du Python hôte et des plugins Qt de l'environnement et
   utilise un profil utilisateur ainsi qu'un cache temporaires isolés.
4. Lance la fenêtre Windows native et exige tous les contrôles nommés de la
   qualification, leur succès et une fin de processus observée.
5. Vérifie que l'arbre déplacé et le candidat n'ont pas changé pendant le contrôle.

La distribution préparée n'est publiée localement qu'après cette vérification.
Le ZIP est relu (membres, tailles, SHA-256 des octets décompressés) et comparé à
l'inventaire complet. Le dossier, le ZIP et son manifeste sont préparés avant
tout remplacement ; les livrables précédents sont conservés jusqu'au succès
des renommages, avec restauration en cas d'échec.

- Programme : `dist/Fireblade/Fireblade.exe` (garder `_internal` à côté).
- Archive : `dist/Fireblade-<version>-win64.zip`.
- Manifeste : `dist/Fireblade-<version>-win64.manifest.json`, empreinte de
  l'archive et empreintes de tous les fichiers.
- Rapport développeur : `artifacts/windows-bundle.json` après succès.
  En cas d'échec avant promotion, conserver aussi les rapports
  `artifacts/windows-bundle-*.json`.

Les contrôles couvrent notamment le démarrage natif, les ressources intégrées,
CSV en lecture seule et Unicode, groupes et précision numérique, export
verrouillé puis repris, presse-papiers, réouverture, annulation d'import,
couleurs, onglets/sessions, XLS/XLSX, règles globales, annotations collectives,
fixtures Plaso, layouts officiels et transformations temporelles. Le helper
.NET intégré est réellement exécuté avec les DLL de qualification, y compris
annulation et rechargement. Les versions et notices collectées proviennent du
graphe résolu des dépendances de construction ; l'inventaire de fichiers et
leurs empreintes attestent le contenu distribué, sans constituer à eux seuls
une revue de conformité des licences.

## Reproduire

Depuis la racine du dépôt, sous Windows x64 :

```powershell
python -m scripts.windows.build
python -m scripts.windows.verify --exe dist/Fireblade/Fireblade.exe --report artifacts/verification-manuelle.json
```

Le chemin du rapport de vérification doit être nouveau. Pour lancer directement
les contrôles internes (sans la comparaison exhaustive du bundle par
`scripts.windows.verify`) :

```powershell
.\dist\Fireblade\Fireblade.exe --self-test-report "$env:TEMP\fireblade-controle.json"
```

Le lanceur `scripts\windows\Verifier.cmd` utilise également le dossier onedir.

## Qualification visuelle et volumétrique

La matrice visuelle teste les profils **applicatifs** clair et sombre à quatre
facteurs Qt relatifs (1, 1,25, 1,5 et 2). Chaque exécution utilise un profil
LocalAppData distinct, sans modifier le registre de l'utilisateur. Le rapport
vérifie le thème réellement appliqué, le contraste, les captures et le ratio
DPI effectivement observé par rapport au facteur de base du runner. Il ne
démontre pas le changement physique de DPI d'un moniteur ni la compatibilité
avec chaque préférence globale de Windows.

Le parcours de charge utilise uniquement le CSV synthétique publié d'environ
3 GiB, sans régénération. Les deux contrats de métadonnées indépendants et le
SHA-256 sont vérifiés avant utilisation. `--gib 3` désigne cette taille fixe ;
une autre taille est refusée. Le mode lecture seule d'origine est restauré
après le test. La qualification exige l'identité du dataset et les familles
de contrôles attendues, pas seulement le statut « passed ».

## Limites

Les runners GitHub utilisent leur propre version de Windows (Windows Server
lors d'exécutions précédentes), pas une VM vierge de tout SDK/runtime installé.
Un job séparé vérifie UNC/SMB temporaire et chemins Unicode longs. Les contrôles
automatisés ne remplacent pas les gestes physiques dans l'Explorateur, tous les
dialogues natifs, les partages d'entreprise et leurs politiques
d'authentification, les sessions prolongées sur Windows 10/11 ou les mesures sur
des preuves réelles de plusieurs Go. Les vérifications de scripts avec fichiers
factices sur Linux ne sont pas une qualification Windows native.

Les performances historiques du moteur sont archivées séparément. Aucune
comparaison instrumentée avec Timeline Explorer n'a encore établi un gain sur
une charge Windows représentative.
