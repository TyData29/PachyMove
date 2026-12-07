-- Mots clés que quote_ident() met entre guillemets (tous sauf les non réservés).
SELECT word AS mot
FROM pg_get_keywords()
WHERE catcode <> 'U'
