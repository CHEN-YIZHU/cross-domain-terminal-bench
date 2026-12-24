# Run records

The launcher writes raw Harbor jobs and a summary to a unique directory per execution. Raw jobs are ignored by Git to avoid committing provider metadata or private credentials. Reviewed runs are stored under `evidence/`. Never mount this tree in a task.
