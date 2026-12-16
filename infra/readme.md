# Infra

The AWS side of stream-lines, as seven CDK stacks:

- **StreamLines-Infra** stays up: the network, InfluxDB on its own machine, and a bastion to reach it.
- **StreamLines-Parthenon** stays up: the Glue database and the Athena workgroup. Termination protection keeps it from being deleted.
- **StreamLines-Services** comes and goes: the services and [Tug](../tug/readme.md).
- **StreamLines-Experience** stays up: the public face, [Brook](../brook/README.md) on Lambda behind CloudFront, at your domain.
- **StreamLines-Edge** holds its certificate and firewall in us-east-1, where CloudFront needs them.
- **StreamLines-GitHub** is deployed once: the role that lets GitHub Actions upload images and restart services, without stored keys.
- **StreamLines-Budget** is deployed once, in us-east-1 where budgets must be: with `BUDGET_ALERT_EMAIL` in `.env`, it emails you when the month's costs pass each amount in `BUDGET_ALERTS_USD`, by default `66,100`.

Data lives outside the stacks, the InfluxDB drive, in S3, and DynamoDB, so it survives when they are removed.

## Deploy the services

Log in to AWS. Then in `infra/`:

```bash
npm ci
npx cdk diff StreamLines-Services -c runMode=slim
npx cdk deploy StreamLines-Services -c runMode=slim
```

The deploy also creates or updates StreamLines-Parthenon.

| `runMode`        | What runs                                                                                      |
|------------------|------------------------------------------------------------------------------------------------|
| `slim`           | Historical data only: Gather as a scheduled task, Currents, Narwhal, Floorist, Beacons and Tug |
| `budget`         | Also real-time data: Ingest, Ripples and Kinesis. Gather runs all the time                     |
| `core` (default) | The same as `budget`, but Gather and Currents don't use the cheaper Spot machines              |

**The stack deletes itself every day at 17:00 one hour after NYSE regular hours**, to save money. This is alright, as gather will recover from where it left off. To keep the services stack, add `-c autoTeardown=false` and remove it yourself later:

```bash
npx cdk destroy StreamLines-Services
```

A new stack gives Tug a new address, shown as `TugRuntimeArn` after the deploy. The deployed Brook finds it by itself.

## Deploy Brook

Once, bootstrap us-east-1, and make the key pair that signs your tokens:

```bash
npx cdk bootstrap aws://<account>/us-east-1
python3 ../brook/scripts/auth.py --domain brook.example.com
```

Add to `.env` your domain and its Route 53 hosted zone:

```bash
BROOK_DOMAIN_NAME=brook.example.com
BROOK_HOSTED_ZONE_NAME=example.com
```

Then deploy. It also deploys StreamLines-Edge.

```bash
npx cdk deploy StreamLines-Experience
```

The firewall costs about $7 a month. To update Brook, deploy with `-c brookImageTag=<commit ID>`.

## Update a service

A push to `main` tests the service and uploads its image to ECR, tagged `latest` and with the commit ID. Scheduled tasks use it on their next run, and CI restarts the services that run all the time. To restart one by hand, here Currents:

```bash
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SERVICE="$(aws ecs list-services --cluster "$CLUSTER" --query "serviceArns[?contains(@, 'Currents')] | [0]" --output text)"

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
# mounting the drive, installing Docker and starting InfluxDB
sudo tail -n 100 /var/log/cloud-init-output.log
# the watchdog, which restarts InfluxDB after 5 failed health checks in a row
sudo journalctl -u influxdb-watchdog
# is it running?
sudo docker ps
curl -s http://localhost:8086/health
```

## Replace the InfluxDB machine

For example, for a newer Amazon Linux. The data drive stays, but it fits only one machine at a time, so the old machine goes first. Take the services down, then stop the old machine, so that the drive comes off cleanly, and snapshot the drive in case:

```bash
export AWS_DEFAULT_REGION=eu-north-1
INFLUX="$(aws ec2 describe-instances \
  --filters Name=tag:Name,Values='*/InfluxDbEc2Instance' Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)"

aws ec2 stop-instances --instance-ids "$INFLUX"
aws ec2 wait instance-stopped --instance-ids "$INFLUX"
aws ec2 create-snapshot --volume-id <INFLUXDB_FILE_SYSTEM_ID> --description "Before replacing the InfluxDB machine"
npx cdk destroy StreamLines-Infra
```

The Amazon Linux version is pinned in `cdk.context.json`, which stays on your computer, out of Git. Without that file, a deploy takes the newest. For the newest, `npx cdk context` lists the pin, and `npx cdk context --reset <its number>` drops it.

Then deploy as in [step 4](#set-up-a-new-account), with the endpoints. The new machine has a new SSH key, so remove the old one: `ssh-keygen -R '[localhost]:2222'`.

## Set up a new account

Needed once. Everything goes to `eu-north-1`.

**1. Create what lives outside the stacks**

| What             | Details                                                                                                                    |
|------------------|----------------------------------------------------------------------------------------------------------------------------|
| S3 buckets       | Three: one for the app, and one each for the checkpoints of Currents and Ripples                                           |
| ECR repositories | `stream-lines-` +  `beacons`, `brook`, `currents`, `floorist`, `gather`, `influxdb`, `ingest`, `narwhal`, `ripples`, `tug` |
| DynamoDB table   | `StreamLinesGatherTable`, with the string keys `pk` and `sk`                                                               |
| EBS volume       | `gp3` in `eu-north-1a`, left unattached. It holds all InfluxDB data, with its users, tokens and dashboards                 |
| EC2 key pair     | For the InfluxDB machine                                                                                                   |

To create it, and keep its private key to yourself:

```bash
(umask 077; aws ec2 create-key-pair --key-name <name> --query KeyMaterial --output text > ~/.ssh/<name>.pem)
```

**2. Add the secrets** to AWS Secrets Manager

| Secret                                                                            | Key                                                                      |
|-----------------------------------------------------------------------------------|--------------------------------------------------------------------------|
| `prod/alpaca/api`                                                                 | `alpaca.authentication.api-key`, `alpaca.authentication.api-secret`      |
| `prod/fred/api`                                                                   | `fred.authentication.api-key`                                            |
| `prod/alphaVantage/api`                                                           | `alpha-vantage.authentication.api-key`                                   |
| `prod/internal/shared-secret`                                                     | `internal.shared-secret`                                                 |
| `prod/influxdb/admin-token/init`                                                  | Plain text, a long random token of your own                              |
| `prod/influxdb/admin-password/init`                                               | Plain text, the password of the first InfluxDB user                      |
| `prod/influxdb/market-data-historical/read` and `/read-write`                     | `influxdb.token`                                                         |
| `prod/influxdb/market-data-realtime/read` and `/write`                            | `influxdb.token`                                                         |
| `prod/influxdb/training-data/read-write`                                          | `influxdb.token`                                                         |

The `influxdb.token` values come in step 5.

**3. Fill in `infra/.env`.** [lib/settings.ts](lib/settings.ts) lists the names. Any `cdk` command tells which ones are missing.

**4. Deploy the infra.** Upload the [InfluxDB image](../influxdb/readme.md) first. The InfluxDB machine has no internet access, so the first deploy needs extra endpoints.

```bash
npx cdk bootstrap
npx cdk deploy StreamLines-Infra -c enableIEndpoints=true
```

A finished deploy does not mean that InfluxDB runs, because its machine is still installing it. [Log in to the machine](#log-in-to-its-machine) and follow the log:

```bash
sudo tail -f /var/log/cloud-init-output.log
```

It is done when the log says `InfluxDB started`. Check that the health command answers `"status":"pass"`. Only then remove the endpoints, which cost money by the hour:

```bash
npx cdk deploy StreamLines-Infra
```

Later on, always run `npx cdk diff StreamLines-Infra` first. If it wants to replace the InfluxDB machine, [replace it by hand](#replace-the-influxdb-machine) instead.

**5. Create the InfluxDB buckets and tokens.** [Open InfluxDB](#open-influxdb), and log in with `INFLUXDB_INIT_USERNAME` and the password above. Create the buckets named in `.env`, and one token for each secret above.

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
