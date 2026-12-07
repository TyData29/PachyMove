from __future__ import annotations

from qgisaudit_runner.database import chemin_projet, conninfo_affichable


def test_chemin_projet_with_service_follows_qgis_uri():
    assert chemin_projet("service=sig_prod user=moi password=secret", "qgis", "Plan") == (
        "postgresql:///?service=sig_prod&schema=qgis&project=Plan"
    )


def test_chemin_projet_without_service_hides_credentials():
    chemin = chemin_projet("host=10.0.0.5 dbname=sig user=moi password=secret", "qgis", "Plan")
    assert chemin == "postgresql://10.0.0.5:5432/?dbname=sig&schema=qgis&project=Plan"
    assert "secret" not in chemin and "moi" not in chemin


def test_chemin_projet_encode_les_valeurs():
    chemin = chemin_projet("service=sig_prod", "eau potable", "Plan réseau & secteurs #2")
    assert chemin == ("postgresql:///?service=sig_prod&schema=eau%20potable"
                      "&project=Plan%20r%C3%A9seau%20%26%20secteurs%20%232")


def test_chemin_projet_hote_ipv6_entre_crochets():
    assert chemin_projet("host=::1 dbname=sig", "qgis", "Plan") == (
        "postgresql://[::1]:5432/?dbname=sig&schema=qgis&project=Plan")
    assert chemin_projet("host=fe80::1%eth0 port=5433 dbname=sig", "qgis", "Plan").startswith(
        "postgresql://[fe80::1%25eth0]:5433/")


def test_conninfo_affichable_retire_le_mot_de_passe():
    assert "secret" not in conninfo_affichable("host=10.0.0.5 dbname=sig user=moi password=secret")
    assert "user=moi" in conninfo_affichable("host=10.0.0.5 dbname=sig user=moi password=secret")
    assert "secret" not in conninfo_affichable("postgresql://moi:secret@10.0.0.5/sig")
    assert conninfo_affichable("host='non fermee") == "(chaine de connexion illisible)"
