# data/

Nothing here is committed. Runtime data (SQLite DB, indexes, logs) lives in `RUNTIME_DATA_DIR`,
outside OneDrive by default. Raw review CSVs are never copied into this repository; import them by
passing an explicit path to `groww_capstone.jobs.import_reviews`.
