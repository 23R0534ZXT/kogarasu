# Audit ciblé de l'horodatage — 0.16.4

Base publiée : `b377ceb765cf2996aebb0e821d3ff2c7d24169cd`. Audit Superpowers par domaines indépendants, diagnostics RED/GREEN et relecture des valeurs, avec fichiers ordinaires synthétiques, références natives épinglées et comparaisons indépendantes en entiers, calendrier Python/ZoneInfo, métadonnées du système de fichiers et bases DuckDB réouvertes.

**80 nouveaux cas distincts réussis, sans skip ni échec dans la relance intégrée finale.** Autres campagnes ciblées (avec chevauchements, à ne pas additionner) : 169 horloges/grilles ; 57 chronologie ; 95 médias ; 212 lecteurs ; 25 clients ; 21 API/contexte d'alerte ; 61 collecte/profils ; 66 réouverture, paquet, sessions et dispositions. Ruff, syntaxe JS, Host-parité et diff vérifiés.

| Domaine | Nouveaux cas | Vérifications |
| --- | ---: | --- |
| Horloges et moteur | 32 | Unix signé, FILETIME/époques, 100 ns/ns, 1900/2400/9999, offset et fractions, date invalide, DST minuit répété (La Havane), Lord Howe, reçus directs CSV/XLSX. |
| Chronologie | 10 | Epochs fractionnaires, −1 ns, couples date/heure, horloge de repli valide, bornes inclusives, histogramme, repli DST et jour local/UTC, références source et export. |
| Médias | 12 | TAR PAX décimales signées, ZIP NTFS 100 ns et priorité des métadonnées, Info-ZIP local, FAT/exFAT, ext4 et NTFS : accès, modification, changement et création distincts. |
| Lecteurs | 9 | Calendriers XLS/XLSX 1900/1904, préservation du numéro de série fictif, durée et heure seule, journaux et texte, inventaire original exact. |
| Collecte et profils | 7 | Horloges avant la première lecture, empreinte, reçu persistant et reprise manuelle, pas de UTC artificiel pour un champ LOCAL, priorité déclarée et alias non ambigus. |
| API | 5 | Bornes temporelles exactes en chaînes entières, plage inverse refusée, journée 23/25 heures, export, fenêtres d'événements et bords à une nanoseconde. |
| Chromium et Qt | 5 | Axes et sélections à la nanoseconde, date civile impossible non normalisée, UTC/source et changement de dossier, glissement Qt sur 55 ans et inclusion du dernier événement. |

Les champs sources restent intacts. Une heure sans offset ne prouve pas un fuseau : les conventions documentées de projection et leur indicateur d'hypothèse restent nécessaires ; Qt affiche explicitement UTC. Une date inexistante n'est pas remplacée par une date inventée. La collecte conserve les horloges observées avant les lectures de détection ; les reçus anciens sans horloge ne sont pas complétés avec une heure fictive du fichier de travail.

Limites : qualification Linux/DuckDB et Chromium/Qt offscreen ; Windows natif et supports physiques non rejoués. Les horloges de certains décodeurs d'archive externes et GZIP concaténés ne sont pas qualifiées ici. La précision du regroupement des alertes en incidents reste à la microseconde dans ce sous-système ; les fenêtres de contexte d'alerte ont été corrigées à la nanoseconde. Pas de garantie universelle sur tous les producteurs, systèmes de fichiers ou horloges historiques. La campagne a été volontairement bornée au quota demandé.
