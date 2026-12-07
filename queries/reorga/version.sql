-- Version du serveur : security_invoker sur les vues existe à partir de PostgreSQL 15.
SELECT current_setting('server_version_num')::int AS version
