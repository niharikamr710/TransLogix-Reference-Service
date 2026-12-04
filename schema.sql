CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE vehicles (
  tenant text NOT NULL, id text NOT NULL, data jsonb NOT NULL,
  PRIMARY KEY (tenant,id)
);
CREATE TABLE telemetry (
  tenant text NOT NULL, vehicle text NOT NULL, captured timestamptz NOT NULL,
  data jsonb NOT NULL, PRIMARY KEY (tenant,vehicle,captured),
  FOREIGN KEY (tenant,vehicle) REFERENCES vehicles(tenant,id)
);
CREATE TABLE sources (
  tenant text NOT NULL, id text NOT NULL, data jsonb NOT NULL,
  embedding vector(384) NOT NULL,
  lex tsvector GENERATED ALWAYS AS (to_tsvector('simple',data->>'text')) STORED,
  PRIMARY KEY (tenant,id)
);
CREATE INDEX sources_lex ON sources USING gin(lex);
CREATE INDEX sources_scope ON sources(tenant,(data->>'kind'),(data->>'platform'));
CREATE TABLE jobs (
  tenant text NOT NULL, id text NOT NULL, vehicle text NOT NULL, data jsonb NOT NULL,
  vehicle_context jsonb NOT NULL, trace uuid NOT NULL, submitted_by text NOT NULL,
  created timestamptz NOT NULL DEFAULT now(), available timestamptz NOT NULL DEFAULT now(),
  attempts int NOT NULL DEFAULT 0, state text NOT NULL DEFAULT 'queued'
    CHECK (state IN ('queued','complete','failed')),
  result jsonb, PRIMARY KEY (tenant,id),
  FOREIGN KEY (tenant,vehicle) REFERENCES vehicles(tenant,id)
);
CREATE INDEX jobs_pending ON jobs(available,created) WHERE state='queued';
CREATE TABLE decisions (
  tenant text NOT NULL, event text NOT NULL, action text NOT NULL,
  actor text NOT NULL, data jsonb NOT NULL, decided timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant,event,action), FOREIGN KEY (tenant,event) REFERENCES jobs(tenant,id)
);
