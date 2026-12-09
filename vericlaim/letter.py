"""Output writer: draft letter built only from the validated decision."""

from __future__ import annotations

from .models import DecisionRecord

DISCLAIMER = (
    "Document synthetique genere par un prototype de recherche (VeriClaim Mutual est fictif). "
    "Il ne constitue pas une decision d'assurance reelle."
)


def draft(decision: DecisionRecord) -> str:
    refs = ", ".join(c for c in decision.citations if c.startswith("C-")) or "-"
    header = f"Objet : votre declaration de sinistre {decision.claim_id}\n\nMadame, Monsieur,\n\n"
    if decision.decision == "covered":
        body = (
            "Apres examen de votre dossier, nous avons le plaisir de vous informer que le sinistre est pris en "
            f"charge. Le montant eligible a l'indemnisation est de {decision.eligible_amount_eur:g} EUR, "
            f"franchise deduite (clauses {refs}).\n"
        )
    elif decision.decision == "not_covered":
        body = (
            "Apres examen de votre dossier, nous sommes au regret de vous informer que le sinistre declare "
            f"n'entre pas dans le champ de vos garanties (clauses {refs}).\n"
            f"Motif : {decision.explanation}\n"
            "Vous pouvez contester cette decision en nous adressant tout element complementaire.\n"
        )
    else:
        body = (
            "Votre dossier necessite un examen complementaire par un gestionnaire. "
            "Aucune decision n'a encore ete prise. Nous reviendrons vers vous rapidement, "
            "et pourrons vous demander des pieces complementaires.\n"
        )
    return f"{header}{body}\nCordialement,\nService sinistres - VeriClaim Mutual (fictif)\n\n{DISCLAIMER}\n"
