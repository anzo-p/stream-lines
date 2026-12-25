# Infra

The AWS CDK stacks that run StreamLines.

## Stacks

| Stack | Stays up | Idle costs | Content |
|---|---|---|---|
| StreamLines‑GitHub | yes, deployed once | no | The role that lets GitHub Actions upload images and restart services, without stored keys. |
| StreamLines‑Infra | yes | the InfluxDB machine, its drive and the bastion | The network, InfluxDB on its own machine, and a bastion to reach it. |
| StreamLines‑Lake | yes, protected from deletion | no | The Glue database and the Athena workgroup. They could be rebuilt from Parquet files but that takes time. |
| StreamLines‑Pipeline | free to tear down to save costs | the NAT instance and the running ECS tasks | All the computing in the deep backend. When it's back up, historical data recovers fully ([Beacons](../beacons/README.md), [Currents](../currents/readme.md), [Floorist](../floorist/README.md), [Gather](../gather/readme.md) and [Narwhal](../narwhal/readme.md)). Real-time data, the individual trades and quotes, do not ([Ingest](../ingest/readme.md) and [Ripples](../ripples/readme.md)). |
| StreamLines‑Edge | yes | a little: the firewall | The certificates and the firewall for StreamLines-Experience, in us-east-1 for CloudFront. |
| StreamLines‑Mail | yes, deployed once | no | Lets SES send Bridge's sign-in codes. Otherwise 'part of' StreamLines-Experience but DNS needs a few moments until Cognito can see them. |
| StreamLines‑Experience | yes | not really | The public face of the app: [Bridge](../bridge/README.md) behind CloudFront, [Brook](../brook/README.md) on Lambda under `/v1`, and [Tug](../tug/readme.md) on AgentCore, which answers from the Lake. |
| StreamLines‑Budget | if budget alerts desired | no | Emails you when the month's costs pass notification limits that you can set, see lib/settings for `BUDGET_ALERTS_USD`. |

Data lives outside the stacks: on the InfluxDB drive, in S3 and in DynamoDB. It survives when the stacks are removed.

## Deploy

Infra and the images must come from the same commit, because they share settings and `protocol/conversations/settings.json`.

### Find the image for each service

In `infra/`, on an up-to-date `main`:

```bash
git switch main && git pull
TUG_TAG=$(scripts/image-tag.sh tug)
BROOK_TAG=$(scripts/image-tag.sh brook)
```

Each image is tagged with the commit that merged its service into `main`. The script finds that commit on `origin/main`, from any folder or branch, and checks that ECR has its image. If not, it says so and leaves the tag empty. The deploy then stops before it changes anything.

A new tag is what makes CloudFormation update Tug or Brook. With the same tag, it sees no change and leaves the old image running (because synth sees just `latest` again).

### 1. Deploying Pipeline

In `infra/`:

```bash
npm ci
npx cdk diff StreamLines-Pipeline -c runMode=slim
npx cdk deploy StreamLines-Pipeline -c runMode=slim --require-approval broadening
```

The deploy also creates or updates StreamLines-Lake.

| `runMode`        | What runs                                                                                      |
|------------------|------------------------------------------------------------------------------------------------|
| `slim`           | Historical data only: Gather as a scheduled task, Currents, Narwhal, Floorist and Beacons      |
| `budget`         | Also real-time data: Ingest, Ripples and Kinesis. Gather runs all the time                     |
| `core` (default) | The same as `budget`, but Gather and Currents don't use the cheaper Spot machines.             |

**The stack deletes itself every day at 17:00**, one hour after NYSE regular hours, to save money. Gather goes on from where it left off. To keep the stack, add `-c autoTeardown=false`, and remove it manually if needed:

```bash
npx cdk destroy StreamLines-Pipeline
```

### 2. Deploying Experience

The first time, deploy StreamLines-Mail on its own, and wait until SES has verified your domain. That is usually minutes. Cognito refuses a domain that is not verified yet.

```bash
npx cdk deploy StreamLines-Mail
aws sesv2 get-email-identity --region eu-north-1 --email-identity <BROOK_HOSTED_ZONE_NAME> \
  --query VerifiedForSendingStatus   # true when verified
```

The deploy also uploads Bridge's page, so build Bridge first. Without a build, the page stays as it was.

```bash
(cd ../bridge && npm ci && npm run build)
npx cdk deploy StreamLines-Experience -c brookImageTag=$BROOK_TAG -c tugImageTag=$TUG_TAG --require-approval broadening
```

It also deploys StreamLines-Lake, StreamLines-Edge and StreamLines-Mail. Bridge is at `bridge.` your domain, or at `BRIDGE_DOMAIN_NAME` if you set it.

### Let someone in

Bridge is invite-only, and nobody has a password: Cognito emails a code at each sign-in.

```bash
export AWS_DEFAULT_REGION=eu-north-1
POOL="$(aws cloudformation describe-stacks --stack-name StreamLines-Experience \
  --query 'Stacks[0].Outputs[?OutputKey==`UserPoolId`].OutputValue' --output text)"
EMAIL=someone@example.com

# While SES is in its sandbox, it mails only addresses that it has verified. The person clicks a link from AWS.
aws sesv2 create-email-identity --email-identity "$EMAIL"

aws cognito-idp admin-create-user --user-pool-id "$POOL" --username "$EMAIL" --message-action SUPPRESS \
  --user-attributes Name=email,Value="$EMAIL" Name=email_verified,Value=true
```

`aws sesv2 get-account --query ProductionAccessEnabled` tells whether SES is out of its sandbox. Out of it, skip the SES step.

### Remove user

```bash
aws cognito-idp admin-delete-user --user-pool-id "$POOL" --username "$EMAIL"
```

Their refresh token stops working at once, and their access token within 15 minutes.

## Update the other services

A push to `main` tests the service and uploads its image to ECR, tagged `latest` and with the commit ID. Scheduled tasks use it on their next run, and CI restarts the services that run all the time. To restart one by hand, here Currents:

```bash
export AWS_DEFAULT_REGION=eu-north-1
CLUSTER="$(aws ecs list-clusters --query "clusterArns[?contains(@, 'StreamLines')] | [0]" --output text)"
SERVICE="$(aws ecs list-services --cluster "$CLUSTER" --query "serviceArns[?contains(@, 'Currents')] | [0]" --output text)"

aws ecs update-service --cluster "$CLUSTER" --service "$SERVICE" --force-new-deployment
```

To go back to an older image, point `latest` at its commit ID, and restart the service if needed:

```bash
REGISTRY="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.eu-north-1.amazonaws.com"
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY"
docker buildx imagetools create -t "$REGISTRY/stream-lines-gather:latest" "$REGISTRY/stream-lines-gather:<commit ID>"
```

To run Gather at once, see [its readme](../gather/readme.md#run-as-an-ecs-task).

## Change Tug's live settings

Tug reads them once a minute, so no deploy is needed. The value replaces all of them, and a key left out goes back to its default. [Tug's readme](../tug/readme.md#live-settings) lists the keys.

```bash
aws ssm put-parameter --name /stream-lines/tug/live-settings --type String --overwrite \
  --value '{"maxQueryAttempts": 8}'
```

## InfluxDB

### Open it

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

### Check the disk space

On the machine, the data drive is at `/mnt/influxdb-data`:

```bash
df -h /mnt/influxdb-data
```

### Replace the machine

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

Needed once. Everything goes to `eu-north-1`, except Edge and Budget, which go to `us-east-1`.

**1. Create what lives outside the stacks**

| What             | Details                                                                                                                   |
|------------------|---------------------------------------------------------------------------------------------------------------------------|
| S3 buckets       | Three: one for the app, and one each for the checkpoints of Currents and Ripples                                          |
| ECR repositories | `stream-lines-` + `beacons`, `brook`, `currents`, `floorist`, `gather`, `influxdb`, `ingest`, `narwhal`, `ripples`, `tug` |
| DynamoDB table   | `StreamLinesGatherTable`, with the string keys `pk` and `sk`                                                              |
| EBS volume       | `gp3` in `eu-north-1a`, left unattached. It holds all InfluxDB data, with its users, tokens and dashboards                |
| EC2 key pair     | For the InfluxDB machine                                                                                                  |

To create the key pair, and keep its private key to yourself:

```bash
(umask 077; aws ec2 create-key-pair --key-name <name> --query KeyMaterial --output text > ~/.ssh/<name>.pem)
```

**2. Add the secrets** to AWS Secrets Manager

| Secret                                      | Key                                                                 |
|---------------------------------------------|---------------------------------------------------------------------|
| `prod/alpaca/api`                           | `alpaca.authentication.api-key`, `alpaca.authentication.api-secret` |
| `prod/alphaVantage/api`                     | `alpha-vantage.authentication.api-key`                              |
| `prod/internal/shared-secret`               | `internal.shared-secret`                                            |
| `prod/influxdb/admin-token/init`            | Plain text, a long random token of your own                         |
| `prod/influxdb/admin-password/init`         | Plain text, the password of the first InfluxDB user                 |
| `prod/influxdb/market-data-historical/read` | `influxdb.token`                                                    |
| `prod/influxdb/market-data-realtime/write`  | `influxdb.token`                                                    |

and to Parameter Store, as `SecureString`:

| Parameter                                                      | Value                                  |
|----------------------------------------------------------------|----------------------------------------|
| `/prod/alpaca/api-key` and `/api-secret`                       | The Alpaca API key and secret          |
| `/prod/fred/api-key`                                           | The FRED API key                       |
| `/prod/internal/shared-secret`                                 | The same as `internal.shared-secret`   |
| `/prod/influxdb/market-data-historical/read` and `/read-write` | A token                                |
| `/prod/influxdb/market-data-realtime/read`                     | A token                                |
| `/prod/influxdb/training-data/read-write`                      | A token                                |

The tokens come in step 5.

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

Later on, always run `npx cdk diff StreamLines-Infra` first. If it wants to replace the InfluxDB machine, [replace it by hand](#replace-the-machine) instead.

**5. Create the InfluxDB buckets and tokens.** [Open InfluxDB](#open-it), and log in with `INFLUXDB_INIT_USERNAME` and the password above. Create the buckets named in `.env`, and one token for each secret and parameter above.

**6. Let GitHub in, and upload the images.** Deploy the role, and save its address as a variable on GitHub:

```bash
npx cdk deploy StreamLines-GitHub
gh variable set AWS_ROLE_ARN --body "$(aws cloudformation describe-stacks \
  --region eu-north-1 --stack-name StreamLines-GitHub \
  --query 'Stacks[0].Outputs[?OutputKey==`GitHubActionsRoleArn`].OutputValue' --output text)"
```

Only runs on `main` can use the role. If the repository moves or gets a new name, change it in `bin/infra.ts`. Then run the CI/CD workflow of each service on `main`.

**7. Prepare Brook and Bridge.** Bootstrap us-east-1:

```bash
npx cdk bootstrap aws://<account>/us-east-1
```

Add to `.env` your domain's Route 53 hosted zone:

```bash
BROOK_HOSTED_ZONE_NAME=example.com
```

Optionally, `BRIDGE_SIGN_IN_DOMAIN_PREFIX` names Cognito's sign-in pages, which must be unique in the region. The default comes from the hosted zone, such as `example-com-bridge`. `BRIDGE_SIGN_IN_CODES_FROM` sends the codes, `no-reply@` your hosted zone by default.

**8. Optionally, add the budget.** Add `BUDGET_ALERT_EMAIL` to `.env`, and `BUDGET_ALERTS_USD` for other amounts than the default `66,100`. Then:

```bash
npx cdk deploy StreamLines-Budget
```

Then [deploy](#deploy).

## Check

```bash
npm run lint && npx tsc --noEmit && npx cdk synth --quiet
```
