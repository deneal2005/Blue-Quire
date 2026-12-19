UPDATE shop_settings SET value_json = json_set(value_json, '$.max_file_bytes', 31457280)
WHERE setting_key = 'general' AND json_extract(value_json, '$.max_file_bytes') = 10485760;

UPDATE shop_settings SET value_json = json_set(value_json, '$.max_file_bytes', 31457280)
WHERE setting_key = 'general' AND json_extract(value_json, '$.max_file_bytes') > 31457280;
