WITH role AS (
	SELECT * FROM pg_roles WHERE rolname IN ('agent_reader', 'reporting_owner')
),
given_to_everyone_by_initdb AS (
	SELECT classoid, objoid, objsubid, privilege_type
	FROM pg_init_privs, aclexplode(initprivs)
	WHERE grantee = 0 AND objoid IS DISTINCT FROM to_regnamespace('public')
	UNION ALL
	SELECT 'pg_namespace'::regclass, 'information_schema'::regnamespace, 0, 'USAGE'
	UNION ALL
	SELECT 'pg_class'::regclass, oid, 0, 'SELECT'
	FROM pg_class
	WHERE relnamespace = 'information_schema'::regnamespace AND oid < 16384 AND relname !~ '^_pg_'
),
object AS (
	SELECT 'pg_database'::regclass AS classoid, oid, datdba AS owner, datname::text AS name,
		'database' AS kind, 'CONNECT CREATE TEMPORARY' AS rights, false AS open_by_default
	FROM pg_database WHERE datallowconn
	UNION ALL
	SELECT 'pg_namespace'::regclass, oid, nspowner, nspname, 'schema', 'USAGE CREATE', false
	FROM pg_namespace
	UNION ALL
	SELECT 'pg_class'::regclass, oid, relowner, oid::regclass::text,
		CASE relkind WHEN 'S' THEN 'sequence' ELSE 'table' END,
		CASE relkind WHEN 'S' THEN 'USAGE SELECT UPDATE'
			ELSE 'SELECT INSERT UPDATE DELETE TRUNCATE REFERENCES TRIGGER MAINTAIN' END,
		false
	FROM pg_class WHERE relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
	UNION ALL
	SELECT 'pg_proc'::regclass, oid, proowner, oid::regprocedure::text, 'function', 'EXECUTE',
		oid < 16384 AND proacl IS NULL
	FROM pg_proc
	UNION ALL
	SELECT 'pg_type'::regclass, oid, typowner, oid::regtype::text, 'type', 'USAGE',
		oid < 16384 AND typacl IS NULL
	FROM pg_type
	WHERE typcategory <> 'A' AND typtype <> 'm'
		AND (typrelid = 0 OR typrelid IN (SELECT oid FROM pg_class WHERE relkind = 'c'))
	UNION ALL
	SELECT 'pg_language'::regclass, oid, lanowner, lanname, 'language', 'USAGE',
		lanname IN ('internal', 'c', 'sql') AND lanacl IS NULL
	FROM pg_language
	UNION ALL
	SELECT 'pg_largeobject'::regclass, oid, lomowner, oid::text, 'largeobject', 'SELECT UPDATE', false
	FROM pg_largeobject_metadata
	UNION ALL
	SELECT 'pg_tablespace'::regclass, oid, spcowner, spcname, 'tablespace', 'CREATE', false
	FROM pg_tablespace
	UNION ALL
	SELECT 'pg_foreign_data_wrapper'::regclass, oid, fdwowner, fdwname, 'foreign_data_wrapper', 'USAGE', false
	FROM pg_foreign_data_wrapper
	UNION ALL
	SELECT 'pg_foreign_server'::regclass, oid, srvowner, srvname, 'server', 'USAGE', false
	FROM pg_foreign_server
),
held AS (
	SELECT role.rolname, object.*, privilege
	FROM role, object, unnest(string_to_array(rights, ' ')) AS privilege
	WHERE owner <> role.oid AND NOT open_by_default AND CASE kind
		WHEN 'database' THEN has_database_privilege(role.oid, object.oid, privilege)
		WHEN 'schema' THEN has_schema_privilege(role.oid, object.oid, privilege)
		WHEN 'table' THEN has_table_privilege(role.oid, object.oid, privilege)
		WHEN 'sequence' THEN has_sequence_privilege(role.oid, object.oid, privilege)
		WHEN 'function' THEN has_function_privilege(role.oid, object.oid, privilege)
		WHEN 'type' THEN has_type_privilege(role.oid, object.oid, privilege)
		WHEN 'language' THEN has_language_privilege(role.oid, object.oid, privilege)
		WHEN 'largeobject' THEN has_largeobject_privilege(role.oid, object.oid, privilege)
		WHEN 'tablespace' THEN has_tablespace_privilege(role.oid, object.oid, privilege)
		WHEN 'foreign_data_wrapper' THEN has_foreign_data_wrapper_privilege(role.oid, object.oid, privilege)
		WHEN 'server' THEN has_server_privilege(role.oid, object.oid, privilege)
	END
),
held_on_columns AS (
	SELECT role.rolname, attrelid, attnum, format('%s(%I)', attrelid::regclass, attname) AS name, privilege
	FROM role, pg_attribute, unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS privilege
	WHERE attnum > 0 AND NOT attisdropped
		AND has_column_privilege(role.oid, attrelid, attnum, privilege)
		AND NOT has_table_privilege(role.oid, attrelid, privilege)
)
SELECT rolname || ': ' || line FROM (
	SELECT rolname, 'is ' || attribute AS line
	FROM role, LATERAL (VALUES
		(rolsuper, 'SUPERUSER'),
		(rolcreaterole, 'CREATEROLE'),
		(rolcreatedb, 'CREATEDB'),
		(rolcanlogin, 'LOGIN'),
		(rolreplication, 'REPLICATION'),
		(rolbypassrls, 'BYPASSRLS')
	) AS flags (is_set, attribute)
	WHERE is_set
	UNION ALL
	SELECT rolname, 'member of ' || roleid::regrole
	FROM role JOIN pg_auth_members ON member = role.oid
	UNION ALL
	SELECT rolname, 'owns ' || CASE
		WHEN dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
		THEN pg_describe_object(classid, objid, objsubid)
		ELSE 'an object in database ' || dbid END
	FROM role JOIN pg_shdepend ON refclassid = 'pg_authid'::regclass AND refobjid = role.oid AND deptype = 'o'
	WHERE classid <> 'pg_default_acl'::regclass
	UNION ALL
	SELECT rolname, format('%s on %s %s', privilege, kind, name)
	FROM held
	WHERE NOT EXISTS (
		SELECT FROM given_to_everyone_by_initdb AS given
		WHERE given.classoid = held.classoid AND objoid = held.oid AND objsubid = 0
			AND privilege_type = privilege
	)
	UNION ALL
	SELECT rolname, format('%s on column %s', privilege, name)
	FROM held_on_columns
	WHERE NOT EXISTS (
		SELECT FROM given_to_everyone_by_initdb AS given
		WHERE given.classoid = 'pg_class'::regclass AND objoid = attrelid AND objsubid = attnum
			AND privilege_type = privilege
	)
	UNION ALL
	SELECT rolname, format('%s on parameter %s', privilege, parname)
	FROM role, pg_parameter_acl, unnest(ARRAY['SET', 'ALTER SYSTEM']) AS privilege
	WHERE has_parameter_privilege(role.oid, parname, privilege)
	UNION ALL
	SELECT rolname, format('%s by default on "%s" that %s creates', privilege_type, defaclobjtype, defaclrole::regrole)
	FROM role, pg_default_acl, aclexplode(defaclacl)
	WHERE grantee IN (0, role.oid) AND defaclrole <> role.oid
	UNION ALL
	SELECT rolname, format('may have %s connections at once', rolconnlimit)
	FROM role WHERE rolconnlimit <> -1
	UNION ALL
	SELECT rolname, 'starts each session with ' || setting
	FROM role JOIN pg_db_role_setting ON setrole = role.oid, unnest(setconfig) AS setting
) AS lines
ORDER BY rolname, line COLLATE "C"
