\getenv app_password APP_PASSWORD
CREATE ROLE energy LOGIN PASSWORD :'app_password';
CREATE SCHEMA student_schema AUTHORIZATION energy;
GRANT CREATE ON DATABASE student TO energy;
