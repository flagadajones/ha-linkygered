# Geredis Linky pour Home Assistant

Importe dans Home Assistant les consommations d'un compteur Linky géré par
Geredis (Deux-Sèvres), depuis l'espace client `espace-client.linkygeredis.fr`.

Projet non officiel : l'API du portail n'est pas documentée et peut changer.

> **Version 0.1.0, expérimentale** : testée avec un portail simulé, pas encore
> validée avec un compte réel.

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
| `Linky <n°> <poste>` | Un total par jour et par poste (HP, HC...) |

Le premier import couvre jusqu'à deux ans et peut durer quelques minutes.

Sans courbe de charge, le total de la journée est placé à minuit : les vues par
jour, mois et année sont justes, mais pas le détail horaire. L'enregistrement et
la collecte de la courbe s'activent dans l'espace client.

## Capteurs

- Consommation du dernier jour mesuré
- Dernier jour mesuré
- Dernière puissance maximale

Ils portent sur un jour passé. Pour le tableau de bord Énergie, utilisez les
statistiques ci-dessus.

## Limites

- Pas de temps réel : les données sont celles que publie le portail, relues
  toutes les 6 heures.
- La production solaire et les coûts ne sont pas importés.

## En cas de problème

`scripts/test_connexion.py` teste la connexion sans Home Assistant et compare
les totaux du portail à ceux de la courbe de charge :

    pip install aiohttp tzdata
    python scripts/test_connexion.py

Dans Home Assistant, le menu de l'intégration permet aussi de télécharger un
diagnostic. Il ne contient ni identifiants ni numéro de compteur, mais il
contient vos consommations récentes.

## Tests

Sous Linux ou WSL, avec Python 3.14 :

    pip install pytest-homeassistant-custom-component
    pip install -c "$(python -c 'import homeassistant, pathlib; print(pathlib.Path(homeassistant.__file__).parent / "package_constraints.txt")')" habluetooth
    pytest
