# Fiche de recette Kogarasu Host 0.15.3 — 30 novembre 2026

**Version de référence** · Kogarasu Host et Driver 0.15.2, commit `c439a79`.
Les parcours initiaux utilisent les images publiques. Les retests de la
campagne utilisent les sources corrigées ou les images locales construites avec
ces sources. Les corrections sont intégrées à la version 0.15.3.

La [recette exploratoire](EXPLORATORY.md) documente la seconde passe dans
l’interface, ses captures, les menus parcourus et les correctifs supplémentaires.

**Environnement** · Debian 13 x86-64, Python 3.12.14, Chromium 156,
Docker rootless 29.9.2. Les exercices d’effacement portent sur des dossiers
créés pour la recette. Les sources disque et les packs de référence sont montés
en lecture seule pour les tests Docker. La recette vise l’utilisation sur ordinateur.

## Architecture et périmètre

Le moteur Python/DuckDB conserve les analyses et leurs vues. Le service HTTP
FastAPI ouvre les dossiers, expose les routes d’investigation et lance les
travaux d’import et d’analyse. Le client JavaScript organise les vues, les
boîtes de dialogue et les actions. En mode isolé, le driver gère un conteneur et un
montage par dossier, puis relaie le client et ses appels. L’édition historique
Fireblade Desktop utilise Qt et le même moteur. La version 0.7.9 est gelée.

## Parcours et preuves

| État | Parcours | Attendu et preuve |
| --- | --- | --- |
| [x] | Démarrage Docker, version, chargement | `/health` indique 0.15.2. Le parcours Chromium du guide importe 80 lignes, en trouve 20 pour `Interactive logon`, puis retrouve 80 lignes après effacement du filtre. |
| [x] | Revue des onglets et menus à 1 440 × 900 | 101 captures, aucune erreur JavaScript et aucun signalement du contrôle visuel automatisé. Quatre refus HTTP enregistrés pendant le parcours incluent l’export sans annotations, une demande de contexte sans EVTX associé et une déclaration d’indicateur sur une cellule inadéquate. |
| [x] | Thème sombre sur ordinateur | Le test Chromium contrôle le contraste du message d’erreur et de son horodatage. |
| [x] | Pack public compact | 47 contrôles stricts réussis sur huit scénarios. Décompte exact des familles CatScale, 100 000 lignes du volume, 13 événements EVTX, 523 Shellbags, 1 612 lignes WebCache et exports tabulaires. |
| [x] | Lecteurs et détection dans l’image | 16 tests réussis. La détection réelle, les résultats, les règles, les liens vers le contexte EVTX, le graphe et ses exports sont exercés. |
| [x] | Références Windows dans les lecteurs Linux | 16 fichiers comptabilisés, dont deux journaux compagnons. Les trois imports produisent 11 394 lignes, réparties sur 15 lecteurs, avec les mêmes comptes que l’oracle Windows publié. Le lecteur natif SRUM est comparé à la référence SrumECmd. Les 16 SHA-256 sont inchangés. Une ruche Shellbags fournit 523 lignes avec un diagnostic RECmd affiché. |
| [x] | Images RAW FAT12 et E01 FAT12/NTFS | Chromium ouvre et collecte sur deux partitions RAW, importe deux journaux et vérifie les octets, leurs SHA-256 et la stabilité de l’image. Collecte et téléchargement vérifiés sur E01, dont le flux NTFS `$UsnJrnl:$J`. |
| [x] | Refus d’une image ou d’une extraction tronquée | Explorer refuse les sources incomplètes. Le parcours partiel importe la partition intacte et laisse zéro fichier temporaire incomplet. Le défaut de diagnostic est décrit ci-dessous. |
| [x] | Driver, isolation, arrêt, réouverture et effacement | Chromium et Docker réel. 80 lignes conservées après arrêt et réouverture, second dossier isolé, effacement de 10 fichiers sur 10 dans le premier, certificats HTML et DOCX externes exploitables. Le défaut de rafraîchissement est décrit ci-dessous. |
| [x] | Group By de la grille Analyses | 20 tests ciblés, dont neuf dans Chromium. Ils couvrent les branches ouvertes côte à côte, le glisser-déposer de plusieurs colonnes, les résumés et pieds de groupe, la pagination, les caractères de contrôle et un index d’un million de lignes sous une limite DuckDB de 64 Mio. |
| [x] | Grille, filtres, dispositions et annotations | Scénarios Chromium sur les lignes, les règles, les vues, les recherches, la pagination et les changements de disposition. La collecte réelle a également servi au test du groupement et de l’export. |
| [x] | Chronologie, IOC, graphe, suivi et rapports | Scénarios Chromium et API sur les dates, la provenance, les corrélations, les hypothèses, le masquage et les exports HTML/PDF/DOCX/XLSX/CSV. |
| [x] | Cycle de vie et préférences avancées | Scénarios de relance, import annulé, dossier portable, historique, archivage, restauration et persistance des préférences. |
| [x] | Couverture des contrôles | **539 clés statiques sur 539** ont reçu un événement Chromium. Le décompte agrège la suite Host, les essais sur image et les contrôles complémentaires. |
| [x] | CSV 3 Gio | Chromium et image Host publiée. Import de 2 441 216 lignes en 315 s, navigation à la dernière ligne, filtre exact `user042`, CSV exporté de 9 405 lignes contrôlé avec un lecteur indépendant. SHA-256 source inchangé et aucune erreur HTTP ou JavaScript relevée. |
| [x] | Collecte privée fournie | Import Chromium depuis une source en lecture seule. Les 2 674 fichiers et l’archive ont conservé leurs SHA-256. L’import a produit 1 478 analyses et 1 386 061 lignes. Les 118 636 événements EVTX correspondent au comptage indépendant. |
| [x] | Disposition par famille sur la collecte fournie | Chromium et image locale corrigée. 56 analyses et 1 386 061 lignes après reconstruction. |
| [x] | Disposition combinée sur la collecte fournie | Chromium et image locale corrigée. Une grille de 1 386 061 lignes et 12 559 colonnes de données, chargée avec projection. Les empreintes sources sont inchangées. |
| [x] | Fireblade Desktop sous Qt Linux | Exécution hors écran, dont la charge de 320 analyses. Deux échecs repris avec succès. Les parcours natifs Windows et certaines intégrations restent à qualifier sur la révision locale. |
| [x] | Dépôt public et publication | `main`, tag et images 0.15.2 contrôlés. CI Host, conteneurs, journaux Linux et publication réussis sur le commit de référence. Les sept PR Dependabot et le ticket de recrutement restent ouverts. |

## Anomalies confirmées

| Anomalie | Observation sur 0.15.2 | Correction locale et vérification |
| --- | --- | --- |
| Diagnostic ambigu sur un disque partiellement lisible | Deux partitions portent `/VAR/LOG/AUTH.LOG`. Le job rapporte le chemin sans partition et la raison reste en français. La barre d’état ne donne que le compteur. | Les messages affichent la partition, le chemin original et le diagnostic traduit. La régression Chromium utilise deux partitions, avec un fichier tronqué dans la seconde. Elle échoue avant le changement et passe après. |
| Catalogue du driver après effacement | Le dossier n’existe plus sur disque mais reste affiché. La page confinée interroge une URL du conteneur supprimé et reçoit 404. Les certificats sont générés. | Le client retire le dossier effacé et garde le reçu à l’écran. La première correction a été vérifiée dans Chromium avec Docker réel. Les huit tests Chromium du driver et du cycle de vie incluent ensuite le retour de l’espace de travail et le rafraîchissement. |
| Changement de disposition après ajout d’une colonne calculée | Le passage en disposition par famille renvoie HTTP 400 sur la collecte fournie. La reconstruction cherche dans le schéma source une colonne calculée ajoutée par un profil, puis abandonne. | Les dispositions par famille, combinée classique et combinée clairsemée projettent les colonnes sources. Trois tests reproduisent l’erreur puis vérifient les valeurs assemblées et le retour à l’analyse avec sa colonne calculée. |
| Navigation par position avec dates ISO | La grille réutilise la position demandée comme indice de colonne pendant le formatage. Elle peut sélectionner la mauvaise ligne après « Go to… ». | Le formatage utilise son propre indice. Le test reproduit l’erreur sur la position 3 et vérifie la date ISO à sept décimales et la position retournée. |
| Messages en thème sombre | Le diagnostic du journal et son horodatage sont rendus avec des couleurs fixes. Le contraste mesuré descend à 1,67:1. | Les messages utilisent les couleurs du thème. Le contrôle Chromium vérifie un contraste d’au moins 4,5:1 pour les quatre textes examinés. |
| Tests de mise à jour dépendants de l’environnement | Le mode hors ligne désactive aussi les tests qui injectent un faux registre. Un test échoue et un autre peut réussir sans exercer la comparaison. | Les tests qui attendent un échange configurent ce mode explicitement. Les sept tests passent avec `FIREBLADE_UPDATE_CHECK=off`. |
| Assertion Desktop obsolète sur le budget des sessions | Un test cherche un ancien message mentionnant 4 Mo. L’erreur actuelle décrit le dépassement du budget de métadonnées. | Le test vérifie l’erreur réellement produite, la conservation de la session précédente et l’absence de fichier incomplet. |
| Attente fixe dans le test de déplacement de colonnes Qt | En parallèle d’autres opérations de recette, le test peut chercher le fichier avant le déclenchement de la sauvegarde différée. | Le test traite les événements Qt et attend dans une durée bornée la disposition enregistrée. |

## Collecte fournie

Le ZIP de 986 541 590 octets a donné 3 145 214 044 octets de fichiers.
Le CRC des entrées et les SHA-256 ont été contrôlés. L’import par fichier
a duré 25 min 19 s avec les autres tests en cours. Le rapport comporte
2 401 fichiers traités, 183 doublons, 67 entrées avec avertissement et
23 fichiers compagnons. Parmi les 67 entrées avec avertissement, 14 ont
une sortie de lecteur et 53 n’en ont pas. Aucun fichier n’a reçu le statut
d’erreur.
L’oracle EVTX a compté 118 636 événements dans 1 744 blocs des 177 fichiers.
Ce total égale celui produit par EvtxECmd. Les contrôles CRC et de tailles
d’enregistrement de ces blocs passent.

Le dossier a été rouvert avec l’image locale contenant les corrections.
Sur une analyse EVTX de 25 251 lignes, deux branches se sont ouvertes dans
la même grille. L’ouverture d’un sous-groupe a montré ses lignes, puis
le repli d’une branche a préservé la branche voisine. Le téléchargement
CSV a conservé les 25 251 lignes, comptées indépendamment. Aucun échec
HTTP ni erreur JavaScript n’a été relevé sur ce parcours.

Les deux changements de disposition effectués dans Chromium conservent
les 1 386 061 lignes. La reconstruction par famille produit 56 analyses en
6 min 47,5 s. Le passage de ces analyses à la grille combinée produit une
grille clairsemée de 12 559 colonnes de données en 4 min 32,6 s.
Chromium affiche la grille avec une projection de colonnes. Les deux
changements se terminent sans erreur HTTP ou JavaScript. Les 2 674 fichiers
et le ZIP conservent leurs empreintes SHA-256 après ces opérations.

Les noms, captures, exports et empreintes de la collecte sont conservés
dans les artefacts locaux ignorés par Git.

## Group By et Timeline Explorer

Le manuel de Timeline Explorer montre les groupes imbriqués avec leurs
compteurs et plusieurs branches ouvertes dans la même grille. Le Host
prend en charge le glisser-déposer de plusieurs colonnes, l’ouverture et le
repli d’une branche, ainsi que **Ctrl+M** et **Ctrl+K** dans la grille
groupée. Le bouton ↗ conserve la navigation vers une branche isolée.
**Ctrl+K** ouvre la palette ailleurs. Les exports portent sur l’analyse
filtrée, y compris les groupes repliés. Les tableaux Timeline et IOC
gardent leurs commandes de navigation par niveau.
[Manuel Timeline Explorer](https://github.com/EZToolsManuals/EZToolsManuals/blob/main/manuscript/timelineexplorer.txt#L78-L110)

La séquence a été capturée dans Chromium à 1 320 × 760 avec huit événements
d’exemple.

1. [Premier niveau, par canal](screenshots/01-channel.png)
2. [Deuxième niveau, fournisseurs de Security et System ouverts ensemble](screenshots/02-channel-provider.png)
3. [Troisième niveau, deux événements visibles dans Warning](screenshots/03-event-rows.png)
4. [Security replié, System toujours ouvert](screenshots/04-branch-collapse.png)

## Résultats automatisés

| Exécution | Résultat | Rapport |
| --- | --- | --- |
| Suite Host et moteur sous Linux | 2 183 réussis, 23 ignorés, cinq échecs au premier passage. Les cinq ont réussi en relance ciblée. La campagne a mis à jour le scénario de groupement et le test des raccourcis. | `host-full.xml`, `host-rerun.xml`, `final-affected.xml` |
| Suite ciblée Host, moteur et Qt | 301 réussis, dont les régressions du groupement, du driver et des diagnostics disque. | `final-relevant.xml` |
| Changement de disposition et moteur d’import | 97 réussis après correction, dont trois nouvelles régressions et quatre tests Chromium de grilles larges. | `layout-integrated.xml` |
| Suite Fireblade Desktop sous Qt Linux | 413 réussis, cinq ignorés, deux échecs au premier passage. Les deux ont réussi après correction des assertions et de l’attente Qt. | `desktop-tests.xml`, `final-affected.xml` |
| Périmètre lecteurs et détection sous Docker | 16 réussis. | `image-final.xml` |
| Lint, format et syntaxe | Ruff sur `src`, `scripts` et `tests`, contrôle de format sur 529 fichiers Python, syntaxe JavaScript et `git diff --check` réussis. La vérification à la racine signale 11 écarts dans les bancs d’essai et les scripts auxiliaires hors périmètre de lint de la CI. | Terminal |

Les exécutions se recoupent. Les relances ciblées laissent visibles les
résultats initiaux. Windows natif et ses interactions spécifiques avec
SMB, DPI ou certains outils CLR restent à vérifier sur ces sources.

## Dépôt

26 branches distantes au moment de l’audit. Les branches historiques du
produit ont toutes un arbre Git identique à un commit de l’historique de
`main`. La branche de qualification liée à la PR #23 porte un workflow
temporaire. Les PR #27 et #16 ont eu des contrôles automatiques verts sur
leurs instantanés. La PR Ruff #20 a un échec de formatage. La PR #18 a un
échec Windows DPI historique. Les PR #14, #15, #17 et #18 attendent une
validation avec la CI Host actuelle. Le ticket ouvert #6 recrute des
testeurs. [Pull requests](https://github.com/23R0534ZXT/kogarasu/pulls) ·
[Ticket #6](https://github.com/23R0534ZXT/kogarasu/issues/6) ·
[CI de la version](https://github.com/23R0534ZXT/kogarasu/actions/runs/46405341738) ·
[Version publique](https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.15.2)

## État à l’issue de la recette

La qualification native Windows de ces sources et les sept mises à jour de
dépendances restent ouvertes. Les 67 avertissements de lecture de la collecte
figurent dans le dossier d’import conservé dans l’espace de test local.

## Reproduction

Exécuter depuis la racine avec les extras `dev,web,browser,pdf` installés.
La couverture d’interaction utilise les événements Chromium et compte des
clés de contrôle. Une clé atteinte ne valide à elle seule ni le résultat
affiché ni les combinaisons d’options.

```sh
export QT_QPA_PLATFORM=offscreen
export FIREBLADE_CHROMIUM=/usr/bin/chromium
export FIREBLADE_UPDATE_CHECK=off
export FIREBLADE_JS_COVERAGE=artifacts/qa-20261130/coverage
python -m pytest tests --ignore=tests/windows --ignore=tests/ui --ignore=tests/image
python -m scripts.audit.controls "$FIREBLADE_JS_COVERAGE"
python -m scripts.audit.js_coverage "$FIREBLADE_JS_COVERAGE"
```

Les résultats détaillés de cette campagne sont enregistrés dans
`artifacts/qa-20261130/` dans le workspace. Le [rapport de recette du Host](../../../host/RECETTE.md)
documente les commandes du pack et de la CI.
