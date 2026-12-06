## Model Context

- [Tools](tools.py) describes the callable Athena and VWAP tools.
- [Schemas](schemas.py) defines their JSON input contracts and formats the dataset columns for the prompt.
- [Instructions](instructions.py) holds the reusable tool-selection, SQL, market-data, and answer rules.
- [Context](context.py) combines those rules with the table schema, UTC date, and partition range.

Tug assembles this context in process. An MCP adapter can reuse the tool definitions,
schemas, and instruction fragments. [Glue](../aws/glue.py) supplies the dataset columns and
partition layout. The [Bedrock adapter](../aws/bedrock.py) handles Converse requests and message history.
The model loop lives in [workflow.py](../workflow.py). The [30-minute bars dataset](../models/semi_hourly_bar/bars.py)
builds named queries and uses its [query rules](../models/semi_hourly_bar/query.py)
to validate SQL and add partition filters.
The [Athena adapter](../aws/athena.py) executes the prepared queries.
