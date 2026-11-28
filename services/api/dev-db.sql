-- PostgreSQL image initialization for the loopback-only development stack.
CREATE DATABASE graft_directory;
CREATE ROLE graft_app LOGIN PASSWORD 'graft-local-runtime'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
