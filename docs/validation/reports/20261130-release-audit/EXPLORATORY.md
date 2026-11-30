# Recette exploratoire de Kogarasu Host et Driver

Cette passe part d’une bibliothèque vide, puis suit les commandes visibles
dans Chromium sur ordinateur. Les cas jetables et l’image Host 0.15.2 ont
servi aux reproductions. Les retests utilisent les sources corrigées ou une
image dérivée de la même version. Dans Chromium, la recette suit les menus,
fait apparaître les commandes contextuelles avec des données et contrôle
les résultats affichés ou téléchargés.

Résolution de référence de 1 440 × 900. Des variantes de hauteur et des
parcours clavier ont servi à vérifier les zones défilantes et le focus.
Le bureau partagé n’a pas démarré. Les captures et interactions proviennent
de Chromium piloté avec Playwright. Les sélecteurs de fichiers ont été
déclenchés dans le navigateur, puis alimentés par Playwright.

## Depuis l’accueil jusqu’aux données

| État | Parcours | Résultat observé |
| --- | --- | --- |
| [x] | Démarrage à froid et bibliothèque vide | Le bouton de regroupement dépassait au milieu de la page et ouvrait un dialogue sans dossier. Après correction, seules les actions de démarrage restent au centre. Le bouton réapparaît lorsque la bibliothèque contient un dossier. |
| [x] | Création, champs et validation | Le nom vide ou composé d’espaces est refusé. Le message apparaît dans la boîte de dialogue et le focus revient au champ. Un nom valide crée le dossier et l’ouvre. |
| [x] | Import depuis le sélecteur et depuis un chemin | Le CSV de démonstration affiche un aperçu, puis une grille de 80 lignes. Un chemin serveur non lisible donne une erreur dans l’aperçu et l’import reste désactivé. |
| [x] | Retour à la bibliothèque après import | La grille était remplie alors que les compteurs du dossier indiquaient zéro collection et zéro analyse. Le retour à la bibliothèque affiche désormais les compteurs sans rafraîchissement manuel. |
| [x] | Bibliothèque et cycle de vie | Recherche vide et filtrée, édition de la description, regroupement par statut, archivage, affichage des dossiers archivés et réactivation. Le sélecteur et les compteurs ont été contrôlés avec deux dossiers. |
| [x] | Dossier portable | Le navigateur télécharge un fichier `.fireblade` dont le ZIP passe le contrôle CRC. Il contient le CSV et l’analyse. Le réimport affiche deux dossiers et conserve une analyse dans chaque dossier. |
| [x] | Libération de stockage et restauration | Le contrôle refuse l’opération pour un dossier dont la source réside à l’intérieur de son espace de travail. Un dossier avec une source externe est archivé et son espace est libéré. La restauration annonce une analyse et conserve l’archive. |
| [x] | Historique et reprise de lecture | Cocher tout, décocher tout puis relire la sélection avec le lecteur CSV ajoute une seconde analyse au dossier jetable. La restauration d’un point d’historique ramène le dossier à une analyse. |
| [x] | Grille, recherche et tri | La recherche « Interactive logon » donne 20 résultats sur 80, puis revient à 80. Le tri `User` fonctionne dans les deux sens. Le résultat 50 dans le tri ascendant sélectionne la ligne source 67. |
| [x] | Menu de cellule, valeurs distinctes et détails | La commande de cellule entière montre `alice` et permet la copie. Le volet `User` présente `alice`, `bob` et `SYSTEM`. Le détail de provenance affiche le SHA-256. Les détails de ligne et le défilement continu basculent. |
| [x] | Marquage et filtre des favoris | Le clic ajoute une marque rapide, Maj-clic crée le favori. Le filtre conserve la seule ligne attendue. Sans favori, le message décrit la vue filtrée et les 80 lignes reviennent lorsqu’on relâche le filtre. |
| [x] | Groupements imbriqués | `Artifact` puis `User`. Deux branches ouvertes en même temps, un sous-groupe affiche ses lignes et le repli d’une branche laisse l’autre ouverte. |
| [x] | Commandes et téléchargements de grille | Ouverture des éditeurs de filtre, des vues et des colonnes calculées. La colonne `Audit UTC` apparaît dans le classeur relu. Le XLSX conserve les 80 lignes et les comptes par utilisateur, le CSV des favoris contient une ligne et les fichiers de session et de disposition sont des JSON lisibles. |

[Validation du nom](screenshots/case-name-validation.png) · [Group By à trois niveaux](screenshots/03-event-rows.png)

## Parcours détaillés par écran

Le tableau indique les actions exécutées et les résultats observés. Les essais sur la collecte privée de 2 674
fichiers et la qualification de la version publiée figurent dans la
[recette de la version](README.md).

La collecte fournie a aussi été rouverte depuis la grille combinée de
1 386 061 lignes et 12 559 colonnes. Après sélection d’`Artifact`, Chromium
affiche 17 groupes, dont `EVTX` avec 118 636 événements, soit le même total
que le comptage indépendant. Le groupe s’ouvre sur ses lignes et l’effacement
du regroupement rend la grille de départ. La première page des groupes
s’affiche en 4,6 secondes sur cette instance. Le ZIP et ses 2 674 fichiers
ont conservé leurs SHA-256.

| Zone | Vérifications |
| --- | --- |
| Imports et disque | Import d’un fichier et d’un dossier, lecteur choisi, rejeu, mise de côté, aperçu, inventaire, collecte FAT et E01 NTFS. L’aperçu d’une source collectée est en lecture seule. Les compteurs de couverture sont vérifiés pour les anciens classeurs et les sources disque. Les fichiers sélectionnés et les CSV exportés sont relus. |
| Timeline et IOC | Bornes, filtres, graphiques, retour à la source, arrêt d’une tâche et CSV contrôlés par empreinte. La ligne sélectionnée affiche désormais le nom de son analyse. Le bouton Suivant s’arrête à la dernière page, y compris en regroupement. |
| Hayabusa et graphe | Détection sur un EVTX du pack, recherches, niveaux de gravité, groupements, cartes, règles et export. Les compteurs suivent les filtres, les cartes gardent leur pied de panneau accessible et le badge d’un lien ouvre son inspection. Le recentrage actualise le zoom affiché. |
| Actions et suivi | Navigation clavier, actions, indicateurs, machines et comptes, journal, hypothèses et rapports. Le regroupement prend les bonnes colonnes. Le CSV suit le périmètre et le filtre du tableau. Les sorties PDF et HTML destinées au client masquent la valeur de test. |
| Menus, préférences et aide | Règles, raccourcis, mise en page, thème, profils, copie et plugin de démonstration. Les lecteurs et profils restent lisibles. La palette personnalisée garde la base sombre et la case des en-têtes du presse-papiers reflète la préférence après rechargement. |
| Driver | Le portail crée et ouvre un conteneur Docker distinct par dossier avec son propre volume. La création depuis un espace ouvert est vérifiée dans Chromium et Docker. L’effacement normal produit les certificats HTML et Word. Un volume contenant des dossiers imbriqués est protégé et le message indique son emplacement. Les actions portables et les archives de stockage sont disponibles dans Host autonome. |

## Contrôles issus de la revue indépendante

- Une réimportation portable conserve les identifiants de ses actions. Dans la
  liste inter-dossiers, les commandes Terminer, Modifier et Supprimer utilisent
  désormais le dossier et l’action de la ligne sélectionnée. Le dossier d’origine
  conserve son action. L’export inter-dossiers signale un périmètre incomplet et
  demande de rafraîchir lorsqu’un dossier attendu reste inaccessible.
- Le centre de chaque badge du graphe ouvre son propre lien sur une grille de
  25 liens. Quand le tracé manque de place, le badge garde une position distincte
  et un trait le relie à la courbe.
- Deux analyses nommées `events.csv` affichent leur chemin distinct à la sélection
  dans Timeline. Une analyse au nom unique garde un libellé court.
- Une détection Hayabusa combine le dernier résultat terminé de chaque collecte.
  Une collecte à zéro alerte ne masque pas les résultats des autres. Les actions
  de la grille et les liens du graphe conservent l’identité de l’analyse source.
  Arrêter un job préserve les derniers résultats terminés et leur CSV. Une
  erreur du lecteur est signalée comme telle.
- Les anciens classeurs Excel restent exportables et restaurables. L’audit de
  couverture inclut les inventaires de disque et les changements détectés dans
  chaque dossier sélectionné. Le classeur relu préserve ses valeurs et son SHA-256.
- Le bilan de couverture enregistré conserve les références d’analyse quand il
  inclut des inventaires. Le bilan se rouvre depuis le dialogue et ses exports
  JSON et CSV téléchargent de nouveau. Un bilan de 1 478 références passe le
  cycle d’enregistrement et de relecture sous la limite de taille existante.
- Le Driver refuse d’ouvrir ou d’effacer un volume qui contient une autre entrée
  de dossier, même si sa fiche est illisible. Le test conserve les fichiers, le
  conteneur et les certificats lors du refus.

## Vérifications après les correctifs

| Exécution | Résultat | Rapport |
| --- | --- | --- |
| Suite Host générale sur Linux, lancée avant les derniers correctifs | 2 233 réussis, 23 ignorés. Un test attendait encore l’ancien message dans le bandeau. Douze tests du graphe ont expiré pendant la préparation. | `integrated-host.log` |
| Relance des modules Dossiers et Graphe | 31 réussis sur les sources finales après mise à jour du test de validation. Les 13 cas du passage initial sont couverts par cette relance. | `integrated-retest.log` |
| Intégrité des dossiers, couverture, détection, graphe et Driver | 203 tests réussis après les derniers correctifs d’intégrité. | `final-integrity.log` |
| Interactions et fenêtres Host | 305 réussis, deux échecs sur la réouverture et l’export d’un bilan de couverture enregistré. | `final-interaction.log` |
| Relance de la couverture après correction | 22 réussis, dont les deux parcours Chromium en échec et la relecture de 1 478 références. | `coverage-reopen-green.log` |
| Image locale finale et pack de référence | 16 tests réussis après le dernier correctif de couverture. Empreintes des 18 fichiers sources modifiés vérifiées entre le dépôt et l’image. | `validated-image.log` · `validated-image-sources.sha256` |

Les exécutions se recoupent et leurs nombres ne s’additionnent pas.

## Limites de la passe

La recette concerne l’interface de bureau. Les parcours sur périphérique
physique et la qualification native Windows de cette révision restent ouverts.
Quelques rapports présentent des libellés anglais et français mélangés.
Les journaux d’exécution et la collecte de l’utilisateur sont conservés dans
l’espace de test local.
