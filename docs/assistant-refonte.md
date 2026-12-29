# Assistant IA — refonte : audit et état des phases

## Audit (Phase A) — constats sur l'existant

Conservé tel quel (déjà conforme à l'architecture visée) :

- Le modèle ne produit qu'un **plan JSON** validé par liste blanche stricte
  (actions, champs, métriques numériques, regroupements, tris) ; aucun SQL,
  aucun code arbitraire ne vient du modèle.
- Les calculs sont déterministes côté Dominis (`Decimal`, `assistant_query`,
  `assistant_anomalies`, extraction documentaire), avec sources affichées.
- Snapshot sans `blob`/`photo`/`pdf_parts` ; documents personnels bloqués en
  mode distant ; clé Groq en mémoire seule, jamais persistée ; Ollama en
  boucle locale sans proxy ni redirection ; aucun basculement silencieux
  vers Groq (le mode est choisi explicitement, clé + consentements requis).

Écarts corrigés dans ce chantier :

- Le snapshot et la lecture de document utilisaient une connexion **en
  écriture** : remplacées par une connexion SQLite **lecture seule dédiée**
  (`mode=ro`), qui rend toute écriture impossible au niveau SQLite.
- Modèle par défaut `qwen3:4b` (pointe sur la variante Thinking-2507 dans la
  bibliothèque Ollama) → cible explicite
  `qwen3:4b-instruct-2507-q4_K_M` (≈ 2,5 Go, Apache-2.0), configurable.
- Aucune optimisation de conversation (épinglage, projets, recherche,
  périmètre multi-SCI), création d'une conversation vide persistante,
  Entrée n'envoyait pas, aucune réponse streamée, bouton d'arrêt sans effet
  sur l'inférence en cours, aucun test automatisé de l'assistant.
- Étiquette Groq « Qwen 3.8 27B » supprimée des écrans (mode distant
  secondaire, désormais relégué dans la configuration du modèle).

## Décisions structurantes

- **Aucune migration de schéma** de la base patrimoniale : projets,
  épinglages et périmètres multi-SCI sont stockés dans la clé `assistant_org`
  des réglages existants (JSON `meta`), donc inclus dans les
  sauvegardes/restaurations et compatibles avec les anciennes bases.
- **Périmètre** : liste de SCI par conversation (vide = toutes). Après des
  messages, seul l'élargissement est accepté côté serveur ; un rétrécissement
  est refusé (nouvelle conversation exigée) pour éviter toute réinjection de
  contexte d'une société exclue.
- **Streaming** : le plan et les calculs restent déterministes ; une
  explication rédigée par le modèle est ensuite diffusée en SSE, puis
  **validée** (chaque nombre du texte doit exister dans le rapport) avant
  d'être enregistrée. En cas d'échec, le texte déterministe de Dominis fait
  foi. L'arrêt coupe réellement le flux Ollama.
- **Brouillon de conversation** : rien n'est créé en base tant que le premier
  message n'est pas envoyé ; quitter un brouillon l'abandonne sans trace.
- **Pièces jointes** : extraction serveur temporaire (PDF texte, TXT/MD/CSV,
  DOCX/XLSX, 10 Mo max), texte injecté comme donnée non fiable pour le seul
  envoi courant ; seuls les noms sont conservés dans l'historique. Les
  images sont refusées explicitement (modèle texte, pas d'OCR installé).
- **Voix** : dictée et lecture via les API natives du navigateur quand elles
  existent (boutons masqués sinon) ; aucun enregistrement conservé.
  Whisper local reste une extension ultérieure (Phase F).

## État des phases

| Phase | État |
|---|---|
| A — Audit et sécurisation | Terminé : connexion RO dédiée, garde numérique, tests `test_assistant.py`. |
| B — Refonte interface | Terminé : pleine hauteur, titre centré en en-tête, sidebar conversations redimensionnable/rétractable, Markdown sûr, copier/écouter/régénérer/modifier, scroll intelligent. |
| C — Conversations et projets | Terminé : brouillon, recherche, épinglées, regroupement chronologique, projets (CRUD, déplacement, suppression sans perte), périmètre multi-SCI serveur. |
| D — Moteur local | Avancé : détection Ollama/modèles, modèle recommandé mis en avant, installation guidée avec progression/annulation, configuration persistée, streaming SSE. Reste : mesures sur le matériel réel et MLX-LM (ultérieur). |
| E — Intelligence métier | Partiel : outils déterministes existants conservés et durcis ; graphiques existants (barres de regroupement) réutilisés. Reste : génération de graphiques/PDF demandée à l'assistant (téléchargeables, jamais auto-archivés). |
| F — Extensions | Partiel : dictée + lecture natives, pièces jointes texte/PDF. Reste : Whisper local, OCR/images, conversation vocale temps réel. |

## Vérifications restant manuelles (matériel réel)

- Mac mini M4 : installer le modèle depuis la configuration de l'assistant,
  mesurer premier token / vitesse / mémoire à contexte 8 192, tester en
  plein écran avec écran externe et en fenêtre pywebview (dictée).
- Windows : même parcours (binaire Ollama détecté sous `%LOCALAPPDATA%`).
- Aucune mesure de performance n'est présentée comme acquise tant que ces
  essais réels n'ont pas été faits.
