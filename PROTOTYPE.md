# VeriClaim - prototype de l'equipe

Niveau vise : **intermediaire** (deux modalites + formulaire, EvidenceStore, RAG contractuel avec citations verifiees, score de fraude explicable, revue humaine), avec trois elements du niveau avance : orchestration parallele, arbitre aveugle aux pieces brutes et portail de demonstration.

## Installation et lancement

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Tests automatises (4 cas de reference + perturbations + tracabilite)
.venv/bin/python -m pytest -q

# Banc d'evaluation -> results/
.venv/bin/python -m eval.run_eval

# Demonstration web -> http://127.0.0.1:8000
.venv/bin/uvicorn api.app:app --reload
```

Aucune cle d'API, aucun service cloud et aucun telechargement de modele ne sont necessaires. Python 3.11 ou plus recent.

## Architecture

```text
Dossier (formulaire + images + devis)
  -> validation            fichiers manquants / non supportes -> invalid_input
  -> classification        domaine auto (regles)
  -> specialistes en parallele (ThreadPoolExecutor)
       form_agent          champs du formulaire
       policy_agent        garanties, periode, franchise
       image_agent         zone + gravite du dommage (SVG synthetiques ; backend vision enfichable)
       document_agent      montant, date, zone du devis (texte ; PDF si pypdf present)
  -> EvidenceStore         schema Pydantic = contracts/evidence-store.schema.json
  -> audit                 coherence + signaux de fraude (lit uniquement l'EvidenceStore)
  -> contract_rag          BM25 sur les clauses du contrat, decoupees par section
  -> arbitre aveugle       regles du contrat ; recoit EvidenceStore + clauses retrouvees
  -> validateur            rejette toute citation inexistante -> citation_invalid
  -> lettre                projet de lettre a partir de la decision validee
```

| Fichier | Role |
| --- | --- |
| [vericlaim/models.py](vericlaim/models.py) | Schemas Pydantic (entree, EvidenceStore, decision, etats d'erreur) |
| [vericlaim/orchestrator.py](vericlaim/orchestrator.py) | Coordinateur deterministe, erreurs, latences |
| [vericlaim/agents/](vericlaim/agents/) | Specialistes formulaire, police, image, document |
| [vericlaim/audit.py](vericlaim/audit.py) | Auditeur de coherence et agregateur de fraude |
| [vericlaim/contract.py](vericlaim/contract.py) | Index des clauses et recherche BM25 |
| [vericlaim/arbiter.py](vericlaim/arbiter.py) | Arbitre aveugle, raisonnement cite |
| [vericlaim/citations.py](vericlaim/citations.py) | Validateur de citations |
| [vericlaim/perturb.py](vericlaim/perturb.py) | Generateur de perturbations (split de test) |
| [eval/run_eval.py](eval/run_eval.py) | Banc d'evaluation et metriques |
| [api/app.py](api/app.py), [web/index.html](web/index.html) | API FastAPI et page de demonstration |

## Regles de decision (arbitre)

Appliquees dans cet ordre, chacune avec ses citations :

1. Dossier non evaluable (police inconnue, date invalide) -> revue humaine (C-03).
2. Evenement exclu (`mechanical_failure`) -> non couvert (C-02) ; garantie non souscrite ou sinistre hors periode -> non couvert (C-01).
3. Piece requise manquante ou inexploitable (devis, photo montrant le dommage, description) -> revue humaine, aucune conclusion de couverture (C-03).
4. Contradiction materielle (devis anterieur au sinistre, montant declare different du devis d'un facteur > 2) ou score >= 0.50 -> revue fraude (C-01, C-04).
5. Signal faible ou score >= 0.30 -> revue humaine (C-04).
6. Sinon couvert : montant eligible = devis - franchise (C-01, C-05).

Une exclusion passe avant la revue fraude : quand rien n'est paye, les signaux sont conserves pour information mais ne bloquent pas la decision.

## Score de fraude

Combinaison noisy-OR de signaux explicables : `score = 1 - (1 - 0.05) * prod(1 - poids)`. Chaque signal cite les `evidence_id` qu'il utilise.

| Signal | Poids | Materiel (C-04) |
| --- | ---: | :---: |
| `estimate_predates_incident` - devis anterieur au sinistre | 0.35 | oui |
| `amount_mismatch_major` - ecart declare/devis > x2 | 0.30 | oui |
| `amount_mismatch_minor` - ecart x1.3 a x2 | 0.10 | |
| `severity_mismatch` - gravite declaree vs observee | 0.15 | |
| `declared_damage_not_visible` - zone declaree intacte sur photo | 0.15 | |
| `image_estimate_zone_mismatch` - zone du devis absente des photos | 0.15 | |
| `estimate_unrelated_to_declared_event` - devis sans rapport avec l'evenement | 0.10 | |
| `incident_soon_after_policy_start` - sinistre < 30 jours apres souscription | 0.10 | |

Seuils : 0.30 revue humaine, 0.50 revue fraude. Un score eleve n'est **jamais** une preuve de fraude : il oriente vers un humain. Quand des pieces manquent, le score est marque non fiable (`fraud_risk = unknown`). Les poids sont fixes a la main, pas appris : aucun jeu etiquete de fraude n'a ete utilise.

## Resultats

Chiffres produits par `python -m eval.run_eval` (detail dans [results/eval-report.md](results/eval-report.md) et [results/metrics.json](results/metrics.json)) :

| Metrique | Dev (4 cas) | Perturbations (17 cas) |
| --- | ---: | ---: |
| Exactitude decision | 100 % | 100 % |
| Exactitude routage | 100 % | 100 % |
| Clauses requises citees | 100 % | 100 % |
| Rappel RAG des clauses requises | 100 % | 100 % |
| Decisions avec citation invalide | 0 % | 0 % |
| Taux de revue humaine / fraude | 50 % | 76.5 % |
| Revue fraude precision / rappel | 1.0 / 1.0 | 1.0 / 1.0 (2 positifs) |
| Latence moyenne / p95 par dossier | ~1.4 / ~2.9 ms | ~1.1 / ~1.4 ms |

Controles supplementaires :
- extraction sur `data/sample-claim` : 100 % des champs attendus (date, montant, zone et gravite des 3 images) ;
- arbitre aveugle : 21/21 decisions identiques apres suppression des pieces brutes ;
- injection de citations : 42/42 decisions falsifiees (`ev-invented-proof`, `C-99`) rejetees.

**Lecture honnete de ces chiffres.** Les regles et les labels des perturbations ont ete ecrits par la meme equipe, a partir du contrat : 100 % mesure la coherence du systeme avec ses propres specifications, pas sa performance sur des dossiers reels. Le jeu est petit (21 cas, 2 positifs fraude), donc precision et rappel de fraude ne sont pas statistiquement significatifs. Un vrai jeu de reference, cache et etiquete par un tiers, reste necessaire.

## Etats d'erreur

| Etat | Exemple teste |
| --- | --- |
| `invalid_input` | police inconnue (PRT-06), aucune piece (PRT-07), .docx (PRT-08), date invalide (PRT-17) |
| `low_quality` | photo corrompue (PRT-02), document binaire (PRT-12) |
| `extraction_failed` | PDF sans lecteur (PRT-09), photo sans modele de vision (PRT-10), devis sans montant (PRT-11) |
| `citation_invalid` | tests d'injection ; clause citee mais non retrouvee |
| `needs_human_review` | toute decision non automatique |

Le graphe va toujours jusqu'au bout : une panne d'agent devient un etat visible dans `stages` et dans `evidence_store.stage_errors`.

## Partie deterministe et partie probabiliste

Tout est deterministe dans cette version : extraction par regles, BM25, regles de decision. Le prototype ne fait aucun appel a un LLM. C'est un choix : chaque decision est reproductible et explicable. Les points d'extension prevus sont :
- `image_agent.register_vision_backend()` pour un detecteur entraine sur VehiDE ou CarDD (photos reelles) ;
- un LLM pour la redaction de la lettre ou de l'explication, derriere le meme validateur de citations.

## Limites connues

- **Images** : seules les illustrations SVG synthetiques sont analysees (lecture des libelles et du marqueur rouge). Les photos reelles sont refusees proprement (`extraction_failed`) tant qu'aucun modele de vision n'est branche.
- **PDF** : lus seulement si `pypdf` est installe (dependance optionnelle non installee) ; pas d'OCR.
- **Audio** : non traite.
- **Extraction du devis** : expressions regulieres adaptees au format synthetique ; un autre format de devis donnera `extraction_failed`.
- **RAG** : BM25 sur 5 clauses en anglais ; pas d'encodage dense ni de reordonnanceur, pas de gestion des renvois et avenants.
- **Support des citations** : le validateur verifie l'existence des preuves et des clauses, pas automatiquement que le texte soutient l'affirmation (controle manuel).
- **Fraude** : poids manuels, non calibres ; pas d'historique de sinistres.
- **Faux positifs possibles** : un devis etabli avant le sinistre peut etre une erreur de saisie de date ; une photo qui ne montre pas la zone declaree peut simplement etre mal cadree. C'est pourquoi ces cas vont en revue et ne sont jamais refuses automatiquement.

## Cout et latence

Aucun appel payant : cout marginal ~0 EUR par dossier, CPU uniquement. Latence ~1-3 ms par dossier sur un portable. Avec un modele de vision ou un LLM, le cout et la latence seraient domines par ces appels et devraient etre mesures par agent (le champ `latency_ms` de chaque etape le permet deja).

## Questions de soutenance

- **Deterministe ou probabiliste ?** Tout est deterministe ; les points probabilistes futurs (vision, LLM) passent par l'EvidenceStore et le validateur.
- **Comment l'arbitre est-il prive des pieces brutes ?** `arbiter.decide(store, clauses)` ne recoit aucun chemin de fichier ; un test supprime les fichiers puis reexecute l'arbitre (`test_arbiter_is_blind_to_raw_files`).
- **Comment detecter une citation inventee ?** `citations.validate` : chaque `evidence_id` doit exister dans l'EvidenceStore, chaque clause dans le contrat et dans les clauses retrouvees ; sinon `citation_invalid` et revue humaine.
- **Quels cas vont obligatoirement a un humain ?** Piece manquante ou illisible, police inconnue, contradiction materielle, signal faible, citation invalide.
- **Qu'est-ce qui n'est pas mesure ?** Les performances sur des photos et devis reels, le soutien semantique des citations et la calibration du score de fraude.

## Donnees et licences

Uniquement les donnees synthetiques du depot (`data/sample-claim`, `data/synthetic-dataset`). VehiDE (Apache 2.0) et CarDD (formulaire de licence) ne sont pas utilises dans cette version. Aucune donnee personnelle et aucun secret.
