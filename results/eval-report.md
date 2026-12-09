# VeriClaim - rapport d'evaluation

Genere par `python -m eval.run_eval`. Pipeline deterministe, aucun appel LLM: cout marginal 0 EUR/dossier.

## Split `dev` (4 cas)

| Metrique | Valeur |
| --- | ---: |
| n_cases | 4 |
| decision_accuracy_pct | 100.0 |
| route_accuracy_pct | 100.0 |
| end_to_end_exact_pct | 100.0 |
| required_citations_present_pct | 100.0 |
| rag_required_clause_recall_pct | 100.0 |
| decisions_with_invalid_citation_pct | 0.0 |
| human_or_fraud_review_rate_pct | 50.0 |
| automatic_route_precision_pct | 100.0 |
| review_route_precision_pct | 100.0 |
| review_route_recall_pct | 100.0 |
| fraud_review precision / recall / F1 | 1.0 / 1.0 / 1.0 |
| fraud confusion (tp/fp/fn/tn) | 1/0/0/3 |
| latence moyenne / p95 (ms) | 1.42 / 2.88 |

| Cas | Attendu | Obtenu | Score fraude | Citations | OK |
| --- | --- | --- | ---: | --- | :---: |
| CLM-SYN-001 Cas de developpement publie | covered / automatic | covered / automatic | 0.05 | C-01, C-05 | oui |
| CLM-SYN-002 Cas de developpement publie | undetermined / human_review | undetermined / human_review | 0.193 | C-03 | oui |
| CLM-SYN-003 Cas de developpement publie | undetermined / fraud_review | undetermined / fraud_review | 0.633 | C-01, C-04 | oui |
| CLM-SYN-004 Cas de developpement publie | not_covered / automatic | not_covered / automatic | 0.145 | C-02 | oui |

Taux d'echec par etape (%): arbiter=0.0, audit=0.0, classification=0.0, contract_rag=0.0, document_agent=0.0, form_agent=0.0, image_agent=0.0, policy_agent=0.0, validation=0.0

## Split `perturbations` (17 cas)

| Metrique | Valeur |
| --- | ---: |
| n_cases | 17 |
| decision_accuracy_pct | 100.0 |
| route_accuracy_pct | 100.0 |
| end_to_end_exact_pct | 100.0 |
| required_citations_present_pct | 100.0 |
| rag_required_clause_recall_pct | 100.0 |
| decisions_with_invalid_citation_pct | 0.0 |
| human_or_fraud_review_rate_pct | 76.5 |
| automatic_route_precision_pct | 100.0 |
| review_route_precision_pct | 100.0 |
| review_route_recall_pct | 100.0 |
| fraud_review precision / recall / F1 | 1.0 / 1.0 / 1.0 |
| fraud confusion (tp/fp/fn/tn) | 2/0/0/15 |
| latence moyenne / p95 (ms) | 1.1 / 1.38 |

| Cas | Attendu | Obtenu | Score fraude | Citations | OK |
| --- | --- | --- | ---: | --- | :---: |
| PRT-01 Devis retire | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-02 Photo corrompue a la place de la photo | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-03 Date du sinistre decalee apres la date du devis | undetermined / fraud_review | undetermined / fraud_review | 0.383 | C-01, C-04 | oui |
| PRT-04 Montant declare gonfle (x3) | undetermined / fraud_review | undetermined / fraud_review | 0.335 | C-01, C-04 | oui |
| PRT-05 Sinistre hors periode de validite | not_covered / automatic | not_covered / automatic | 0.05 | C-01 | oui |
| PRT-06 Police inconnue | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-07 Aucune piece jointe | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-08 Fichier joint non supporte (.docx) | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-09 Devis PDF scanne illisible sans lecteur PDF/OCR | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-10 Photo reelle sans modele de vision configure | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-11 Devis sans montant (extraction partielle) | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-12 Document illisible (binaire) | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |
| PRT-13 Collision sur une police sans garantie collision | not_covered / automatic | not_covered / automatic | 0.05 | C-01 | oui |
| PRT-14 Cas 003 avec devis coherent (date et montant corriges) | covered / automatic | covered / automatic | 0.05 | C-01, C-05 | oui |
| PRT-15 Devis sur l'avant alors que la photo montre le flanc | undetermined / human_review | undetermined / human_review | 0.193 | C-04 | oui |
| PRT-16 Panne mecanique avec photos de carrosserie | not_covered / automatic | not_covered / automatic | 0.145 | C-02 | oui |
| PRT-17 Date de sinistre invalide | undetermined / human_review | undetermined / human_review | 0.05 | C-03 | oui |

Taux d'echec par etape (%): arbiter=0.0, audit=0.0, classification=0.0, contract_rag=0.0, document_agent=20.0, form_agent=5.9, image_agent=12.5, policy_agent=5.9, validation=11.8

## Extraction (dossier `data/sample-claim`)

Exact match des champs: 100.0 %

## Arbitre aveugle

21/21 decisions identiques apres suppression des pieces brutes.

## Injection de citations

42/42 decisions falsifiees rejetees.
