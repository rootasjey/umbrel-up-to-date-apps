# Calendar Feed Sync

Synchroniseur périodique de flux ICS vers des collections CalDAV. La première
source configurée est ARTE NextLive. Chaque collection reçoit les événements
de sa propre source.

## Installation sur Umbrel

Le paquet dépend de Radicale et utilise le réseau `umbrel-calendar-dav`.
Après installation, ouvre les données de l’app dans Umbrel, sous
`/Apps/up-to-date-calendar-feed-sync/data`.

1. Dans les réglages avancés du service `worker`, définis
   `RADICALE_PASSWORD` avec le mot de passe de l’app Radicale. Le fichier
   local `radicale-password` est également accepté. Utilise le compte
   `radicale` par défaut.
2. Le fichier `calendars.json` est créé au premier démarrage. Il contient
   l’adresse du serveur, l’intervalle en heures et les abonnements.
3. Redémarre Calendar Feed Sync depuis Umbrel après modification pour lancer
   une synchronisation immédiatement. La page de l’app et ses journaux affichent
   le résultat.

Conserve le mot de passe dans les données locales de l’app. Il ne doit jamais
être ajouté au dépôt Git.

## Ajouter un abonnement

Ajoute une entrée à la liste `calendars` de `calendars.json`, puis redémarre
l’app. Choisis un identifiant `collection` unique, composé de minuscules,
chiffres, tirets ou underscores. Le synchroniseur crée le calendrier dans
Radicale à la première récupération.

```json
{
  "name": "Vacances scolaires",
  "source": "https://exemple.fr/vacances.ics",
  "collection": "vacances-scolaires",
  "enabled": true
}
```

Le fichier complet contient aussi `interval_hours`, `server` et
`username`. Une entrée désactivée conserve ses événements. Pour remplacer
une source par une autre, utilise une nouvelle collection. Le premier
abonnement ARTE adopte la collection `arte-nextlive` déjà créée lors de la
migration. L’adoption exige le même nom et ne porte que sur les ressources
dont le nom correspond à l’UID de la source.

## Fonctionnement

Le processus récupère les flux au démarrage puis à l’intervalle configuré.
Il conserve les UID, les instances de récurrence et les fuseaux présents
dans les flux. Il enregistre dans `state.json` les événements qu’il gère.
Les modifications concurrentes sont signalées comme conflits. Un événement
géré absent de deux récupérations valides est retiré. Un flux vide, invalide
ou une disparition massive suspend les suppressions.

Cette version traite les événements VEVENT. Elle suspend un flux vide,
même si celui-ci ne contient légitimement aucun événement. Elle refuse les
redirections HTTP et les autres types de composants. Les calendriers de
destination sont destinés à la copie du flux.

## Export pour une sauvegarde externe

Si `BACKUP_EXPORT_DIR` désigne un dossier monté en écriture, le programme
produit `calendar-export.zip` à chaque passage. L’archive contient les
collections CalDAV et CardDAV du compte, leur inventaire et `calendars.json`.
Elle est remplacée uniquement après la lecture réussie des collections.
Elle contient des données personnelles en clair sur Umbrel. Configure le
chiffrement de l’outil de sauvegarde avant de l’envoyer dans le cloud.

Cet export permet de réimporter les calendriers et contacts. Pour une
restauration complète du serveur, conserve aussi une sauvegarde des données
Radicale et des réglages Umbrel, notamment les identifiants.

## Sources du programme

Le code Python et les versions de l’image sont publiés dans
[calendar-feed-sync](https://github.com/rootasjey/calendar-feed-sync).
Le fichier Compose utilise une image GHCR versionnée.
