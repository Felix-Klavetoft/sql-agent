CREATE ROLE reporting_owner;
CREATE ROLE agent_reader LOGIN;

REVOKE ALL ON DATABASE postgres, template1, wholesaler FROM PUBLIC;
GRANT CONNECT ON DATABASE wholesaler TO agent_reader;
ALTER ROLE agent_reader SET search_path = reporting;
ALTER ROLE agent_reader CONNECTION LIMIT 8;
ALTER ROLE agent_reader SET temp_file_limit = '64MB';
ALTER ROLE agent_reader SET max_parallel_workers_per_gather = 0;
ALTER ROLE agent_reader SET jit = off;
ALTER ROLE agent_reader SET log_min_messages = fatal;
ALTER ROLE agent_reader SET log_min_error_statement = panic;
ALTER ROLE agent_reader SET track_activities = off;

DROP SCHEMA public;
DROP EXTENSION plpgsql;
REVOKE EXECUTE ON FUNCTION lo_creat(integer), lo_create(oid), lo_from_bytea(oid, bytea) FROM PUBLIC;

ALTER DEFAULT PRIVILEGES FOR ROLE postgres, reporting_owner REVOKE EXECUTE ON ROUTINES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres, reporting_owner REVOKE USAGE ON TYPES FROM PUBLIC;
