# Infra

The AWS side of stream-lines, as three CDK stacks:

- **StreamLines-Infra** stays up: the network, InfluxDB on its own machine, and a bastion to reach it.
- **StreamLines-Services** comes and goes: the services, Athena, and [Tug](../tug/readme.md).
- **StreamLines-GitHub** is deployed once: the role that lets GitHub Actions upload images and restart services, without stored keys.

Data lives outside the stacks, the InfluxDB drive, in S3, and DynamoDB, so it survives when they are removed.

## Deploy the services

Log in to AWS. Then in `infra/`:

```bash
npm ci
npx cdk diff StreamLines-Services -c runMode=slim
npx cdk deploy StreamLines-Services -c runMode=slim
```

| `runMode`        | What runs                                                                                      |
|------------------|------------------------------------------------------------------------------------------------|
| `slim`           | Historical data only: Gather as a scheduled task, Currents, Narwhal, Athena and Tug            |
| `budget`         | Also real-time data: Ingest, Ripples and Kinesis. Gather runs all the time                     |
| `core` (default) | The same as `budget`, but Gather and Currents don't use the cheaper Spot machines              |
| `full`           | The same as `core` for now. The old frontend is switched off in the code                       |

**The stack deletes itself every day at 17:00 one hour after NYSE regular hours**, to save money. This is alright, as gather will recover from where it left off. To keep the services stack, add `-c autoTeardown=false` and remove it yourself later:

```bash
npx cdk destroy StreamLines-Services
```

A new stack gives Tug a new address, shown as `TugRuntimeArn` after the deploy. [Brook](../brook/README.md) needs it.

## Update a service

A push to `main` tests the service and uploads its image to ECR, tagged `latest` and with the commit ID. Gather in `slim` mode and Narwhal use it on their next run, and CI restarts Currents. The others need a restart by hand, here Ripples:

```bash
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SERVICE="$(aws ecs list-services --cluster "$CLUSTER" --query "serviceArns[?contains(@, 'Ripples')] | [0]" --output text)"

aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --force-new-deployment
```

A new stack starts Tug from `latest`. To update a running Tug, deploy with a commit ID:

```bash
npx cdk deploy StreamLines-Services -c runMode=slim -c tugImageTag=<commit ID>
```

To go back to an older image, point `latest` at its commit ID, and restart the service if needed:

```bash
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.eu-north-1.amazonaws.com"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
docker buildx imagetools create -t "$REGISTRY/stream-lines-gather:latest" "$REGISTRY/stream-lines-gather:<commit ID>"
```

To run Gather at once, see [its readme](../gather/readme.md#run-as-an-ecs-task).

## Open InfluxDB

InfluxDB has no public address. Reach it through the bastion with AWS SSM, which needs no SSH keys or open ports. Install the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) first.

```bash
export AWS_DEFAULT_REGION=eu-north-1
BASTION="$(aws ec2 describe-instances \
  --filters Name=tag:Name,Values=influx-ssh-bastion Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)"
INFLUX="$(aws ec2 describe-instances \
  --filters Name=tag:Name,Values='*/InfluxDbEc2Instance' Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)"

aws ssm start-session \
  --target "$BASTION" \
  --document-name AWS-StartPortForwardingSessionToRemoteHost \
  --parameters "host=$INFLUX,portNumber=8086,localPortNumber=8086"
```

Keep it running, and open http://localhost:8086.

### Log in to its machine

Change the ports above to `portNumber=22,localPortNumber=2222`. Then, in another terminal:

```bash
ssh -p 2222 -i ~/.ssh/<KEY_NAME_INFLUXDB>.pem ec2-user@localhost
```

On the machine:

```bash
# installing Docker
sudo tail -n 100 /var/log/amazon/ssm/amazon-ssm-agent.log
# mounting the drive and starting InfluxDB, without a harmless error that repeats every minute
sudo grep -v '!curl' /var/log/cloud-init-output.log | tail -n 100
# is it running?
sudo docker ps
curl -s http://localhost:8086/health
```

## Set up a new account

Needed once. Everything goes to `eu-north-1`.

**1. Create what lives outside the stacks**

| What             | Details                                                                                                                    |
|------------------|----------------------------------------------------------------------------------------------------------------------------|
| S3 buckets       | Three: one for the app, and one each for the checkpoints of Currents and Ripples                                           |
| ECR repositories | `stream-lines-` +  `beacons`, `brook`, `currents`, `floorist`, `gather`, `influxdb`, `ingest`, `narwhal`, `ripples`, `tug` |
| DynamoDB table   | `StreamLinesGatherTable`, with the string keys `pk` and `sk`                                                               |
| EBS volume       | `gp3` in `eu-north-1a`, left unattached. It holds all InfluxDB data, with its users, tokens and dashboards                 |
| EC2 key pairs    | Two, for the bastion and the InfluxDB machine                                                                              |

To create a key pair, and keep its private key to yourself:

```bash
(umask 077; aws ec2 create-key-pair --key-name <name> --query KeyMaterial --output text > ~/.ssh/<name>.pem)
```

All modes but `slim` also need the old frontend's [results lambda](../lambdas/results_stream_pusher) in the app bucket, and its table `StreamLinesWebsocketConnectionTable`.

**2. Add the secrets** to AWS Secrets Manager

| Secret                                                                            | Key                                                                      |
|-----------------------------------------------------------------------------------|--------------------------------------------------------------------------|
| `prod/alpaca/api`                                                                 | `alpaca.authentication.api-key`, `alpaca.authentication.api-secret`      |
| `prod/fred/api`                                                                   | `fred.authentication.api-key`                                            |
| `prod/alphaVantage/api`                                                           | `alpha-vantage.authentication.api-key`                                   |
| `prod/internal/shared-secret`                                                     | `internal.shared-secret`                                                 |
| `prod/influxdb/admin-token/init`                                                  | Plain text, a long random token of your own                              |
| `prod/influxdb/market-data-historical/read` and `/read-write`                     | `influxdb.token`                                                         |
| `prod/influxdb/market-data-realtime/read` and `/write`                            | `influxdb.token`                                                         |
| `prod/influxdb/training-data/read-write`                                          | `influxdb.token`                                                         |

The `influxdb.token` values come in step 5.

**3. Fill in `infra/.env`.** This lists the names it needs:

```bash
grep -rhoE 'process\.env\.[A-Z0-9_]+' bin lib | sort -u
```

**4. Deploy the infra.** Upload the [InfluxDB image](../influxdb/readme.md) first. The InfluxDB machine has no internet access, so the first deploy needs extra endpoints.

```bash
npx cdk bootstrap
npx cdk deploy StreamLines-Infra -c enableIEndpoints=true
```

A finished deploy does not mean that InfluxDB runs, because its machine is still installing it. [Log in to the machine](#log-in-to-its-machine) and follow the log:

```bash
sudo tail -f /var/log/cloud-init-output.log
```

It is done when the log says `Status: Downloaded newer image` and then shows a long container ID. Check that the health command answers `"status":"pass"`. Only then remove the endpoints, which cost money by the hour:

```bash
npx cdk deploy StreamLines-Infra
```

Later on, always run `npx cdk diff StreamLines-Infra` first. If it wants to replace the InfluxDB machine, the endpoints are needed again.

**5. Create the InfluxDB buckets and tokens.** [Open InfluxDB](#open-influxdb), and log in with `INFLUXDB_INIT_USERNAME` and `INFLUXDB_INIT_PASSWORD`. Create the buckets named in `.env`, and one token for each secret above.

**6. Let GitHub in, and upload the images.** Deploy the role, and save its address as a variable on GitHub:

```bash
npx cdk deploy StreamLines-GitHub
gh variable set AWS_ROLE_ARN --body "$(aws cloudformation describe-stacks \
  --region eu-north-1 --stack-name StreamLines-GitHub \
  --query 'Stacks[0].Outputs[?OutputKey==`GitHubActionsRoleArn`].OutputValue' --output text)"
```

Only runs on `main` can use the role. If the repository moves or gets a new name, change it in `bin/infra.ts`. Then run the CI/CD workflow of each service on `main`.

Then [deploy the services](#deploy-the-services).

## Check

```bash
npm run lint && npx tsc --noEmit && npx cdk synth --quiet
```
