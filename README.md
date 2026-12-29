# Geredis Linky pour Home Assistant

Importe dans Home Assistant les consommations d'un compteur Linky géré par
Geredis (Deux-Sèvres), depuis l'espace client `espace-client.linkygeredis.fr`.

Projet non officiel : l'API du portail n'est pas documentée et peut changer.

## Installation

Home Assistant 2025.11 ou plus récent est nécessaire.

1. Installez les fichiers, au choix :
   - avec HACS : **Dépôts personnalisés**, ajoutez
     `https://github.com/flagadajones/ha-linkygered` avec le type
     **Intégration**, puis téléchargez **Geredis Linky** ;
   - à la main : copiez `custom_components/geredis_linky` dans le dossier
     `config/custom_components/` de Home Assistant.
2. Redémarrez Home Assistant.
3. Allez dans **Paramètres > Appareils et services > Ajouter une intégration**
   et cherchez **Geredis Linky**.
4. Saisissez l'e-mail et le mot de passe de l'espace client.

Home Assistant conserve ces identifiants dans sa configuration, comme pour ses
autres intégrations. Ils ne sont envoyés qu'au portail Geredis.

## Tableau de bord Énergie

Dans **Paramètres > Tableaux de bord > Énergie > Réseau électrique**, ajoutez
**soit** le total, **soit** les postes, mais pas les deux : la consommation
serait comptée en double.

| Statistique | Contenu |
|---|---|
| `Linky <n°>` | Total, par heure si la courbe de charge est disponible |
| `Linky <n°> <poste>` | Par poste (HP, HC...) : un total par jour, ou par heure en Tempo |
| `Linky <n°> distributeur <poste>` | Idem, avec les postes du distributeur s'ils diffèrent |
| `Linky <n°> production` | Énergie injectée par jour, à ajouter en **retour au réseau** |

Le premier import couvre jusqu'à deux ans et peut durer quelques minutes.

Sans courbe de charge, le total de la journée est placé à minuit : les vues par
jour, mois et année sont justes, mais pas le détail horaire. L'enregistrement et
la collecte de la courbe s'activent dans l'espace client.

En **Tempo**, la courbe de charge est répartie par heure entre les six postes :
heures creuses de 22 h à 6 h, changement de couleur à 6 h. Un jour dont le
résultat s'écarte des relevés de plus de 1,5 kWh garde un total journalier.

Deux autres statistiques peuvent être affichées avec une carte **Graphique de
statistiques** :

| Statistique | Contenu |
|---|---|
| `Linky <n°> puissance` | Puissance min, moyenne et max de chaque heure (courbe de charge) |
| `Linky <n°> puissance maximale` | Pic de chaque jour, en VA, placé à minuit |

## Capteurs

- **Consommation** : dernier jour mesuré, au total et par poste ; mois et année
  en cours et précédents
- **Index** de chaque poste, fournisseur et distributeur
- **Production** : dernier jour mesuré et index, si le point injecte
- **Puissance maximale** du dernier jour, du mois et de l'année, avec sa date
- **Contrat** : calendriers tarifaires, statut, date de début, niveau de tension
- **Qualité des données** : dernier jour mesuré, nature du relevé (réel ou
  estimé), état de l'enregistrement et de la collecte de la courbe de charge

Ils portent sur une période passée. Pour le tableau de bord Énergie, utilisez
les statistiques ci-dessus.

## Limites

- Pas de temps réel : les données sont celles que publie le portail, relues
  toutes les 6 heures.
- Les coûts ne sont pas importés : le portail ne les fournit pas.
- La production n'a pas encore été vérifiée avec un compte de producteur.
- L'adresse, les contacts et les coordonnées bancaires ne sont pas importés.

## En cas de problème

`scripts/test_connexion.py` teste la connexion sans Home Assistant et compare
les totaux du portail à ceux de la courbe de charge :

    pip install aiohttp tzdata
    python scripts/test_connexion.py

Dans Home Assistant, le menu de l'intégration permet aussi de télécharger un
diagnostic. Il ne contient ni identifiants ni numéro de compteur, mais il
contient vos consommations récentes et le nom des champs renvoyés par le portail.

## Tests

Sous Linux ou WSL, avec Python 3.14 :

    pip install pytest-homeassistant-custom-component
    pip install -c "$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')" habluetooth
    pytest
