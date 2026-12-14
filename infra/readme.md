# Infra

This module provides all cloud infrastructure required to run the App.

## 1. !NB

On stack destroy some resources might fail to teardown completely. _AWS recommends to browse through your console and delete/remove all residual components manually_, lest they incur hourly based costs for mere existence.

## 2. Foundational resources

The app needs the following resource that must live and persist outside the apps Vpc and scope.

### 2.1. Add 3 S3 buckets

With following structures
```
<app bucket>lambdas/
<app bucket>ml/

<bucket for currents>/checkpoints/
<bucket for ripples>/checkpoints/
```
The servises currents and ripples use flink-s3-fs-hadoop for state management and these will do better with dedicated buckets.

### 2.2. Required ECR repositories

These are 'backend', 'currents', 'dashboard', 'gather', 'influxdb', 'ingest', 'narwhal', 'ripples', and they need to be acuirable from CDK like so

```
ecr.Repository.fromRepositoryName(this, 'EcrRepository', '<repo-name>')
```

### 2.3. Add the following Required DynamoDB tables
<table>
  <tr>
    <th>Table or GSI</th>
    <th>Table Name</th>
    <th>Partition Key</th>
    <th>Sort Key</th>
  </tr>
  <tr>
    <td>Table</td>
    <td>StreamLinesWebsocketConnectionTable</td>
    <td>connectionId: S</td>
    <td>-</td>
  </tr>
  <tr>
    <td>GSI onto ..WebsocketConnectionTable</td>
    <td>StreamLinesWebsocketGetConnectionsBySymbolIndex</td>
    <td>symbol: S</td>
    <td>-</td>
  </tr>
  <tr>
    <td>Table</td>
    <td>StreamLinesGatherTable</td>
    <td>pk: S</td>
    <td>sk: S</td>
  </tr>
</table>

### 2.4. Add an EBS drive

A drive is required to persist InfluxDB data through stack destroys and re-deploys. An EBS is much faster and guaranteed cheaper than EFS. Influx stores everything there, including your tokens and dashboards.

Go to AWS Console > EC2 > Elastic Block Store > Volumes > Create Volume. `gp3` with defaults will do. Leave it unmounted. Pass the volume id to the database at influx-ec2-stack.

### 2.5. Deploy the AWS lambdas

```
cd lambdas/<lambda dir>
make
```

## 3. Deplopy the app

### 3.1. CDK deploy commands

1. Bootsrap once
```bash
npm install -g aws-cdk
npm install
npx cdk bootstrap aws://<account>/<region>
```

2. Initial provisioning of infra and basics requires SSM for things in private isolated to initialize
```bash
npm run cdk deploy StreamLines-Infra -c enableBootstrapSsm=true
# on successful deploy remove SSM by calling redeploy without that flag
npm run cdk deploy StreamLines-Infra
```

3. Provisioning of services
```bash
# automatic teardown outside NySe regular hours 9:30 - 16:00
npm run cdk deploy StreamLines-Services

# interim deployment
npm run cdk deploy StreamLines-Services -c AutoTeardown=false
npm run cdk destroy StreamLines-Services
```

### 3.2. Accessing the services

Restart a service from a. latest cfn template and b. newest container image
```bash
aws ecs update-service \
  --cluster <cluster-arn> \
  --service <service-arn> \
  --force-new-deployment
```

Exec into a container
```bash
aws ecs execute-command \
  --cluster <cluster-arn> \
  --task <task-arn> \
  --container <container-name> \
  --interactive \
  --command "/bin/sh"
```

Run an ECS Task manually. This example covers the optional Gather deployment as a task.
```bash
# obtain applicable subnet ids, this fetches the PRIVATE_WITH_EGRESS via NAT
aws ec2 describe-route-tables \
  --filters \
    Name=vpc-id,Values=<vpc-id> \
    Name=route.nat-gateway-id,Values='nat-*' \
  --query 'RouteTables[].Associations[].SubnetId' \
  --output text

# obtain applicable secutiry group id, this fetches the one associate to Gather
aws ec2 describe-security-groups \
  --filters Name=group-name,Values='*Gather*' \
  --query 'SecurityGroups[].GroupId' \
  --output text

aws ecs run-task \
  --cluster <cluster-arn> \
  --task-definition GatherTaskTaskDefinition \
  --launch-type FARGATE \
  --network-configuration 'awsvpcConfiguration={subnets=[subnet-...],securityGroups=[sg-...],assignPublicIp=DISABLED}' \
  --overrides '{
    "containerOverrides": [
      {
        "name": "GatherContainer",
        "environment": [
          { "name": "GATHER_JOB_NAME", "value": "fetch_and_process_index" }
        ]
      }
    ]
  }'
```

### 3.3. InfluxDB tokens

Varioius services will need access to read and/or write to influx. This requires read and write tokens which are nonexistent when system is provisioned for the first time (ie. form a clean EBS).

Use ssh or Session Manager to connect into the EC2 

1. In cdk enable SSM to execute command on target instance
```
   const ssmRole = new iam.Role(this, 'Ec2SsmRole', {
      assumedBy: new iam.ServicePrincipal('ec2.amazonaws.com'),
    });

    ssmRole.addManagedPolicy(
      iam.ManagedPolicy.fromAwsManagedPolicyName('AmazonSSMManagedInstanceCore'),
    );

    const instance = new ec2.Instance(this, 'InfluxDbEc2Instance', {
      ...
      role: ssmRole,
    });
```

3. Run CDK Deploy without the services that will be using Influx by commenting them out (ripples, backend..). This is _not strictly necessary_ as they might either not yet make actual calls to influx or those calls will only fail on isufficient authorization.

4. Inside the EC2 isnstance (sudo) docker exec into the influxdb container  and issue tokens

Prefer separate tokens for read and write
```bash
influx auth create \
  --host http://localhost:8086 \
  --org <organization> \
  --read-buckets \ 
  --write-buckets \
  --description "write-token" \
  --token <from DOCKER_INFLUXDB_INIT_ADMIN_TOKEN in cdk>
```

5. Pass those tokens to the client services via ENVs, enable those services and redeploy CDK.

6. **Or if you have the bastion running**, just [open the tunnel](#41-access-influxdb-from-your-own-computer) and navigate to `http://localhost:8086`. Then login with the credentials given as envs at influx stack and manage the buckets and tokens in the provided _Influx Data Explorer_ UI.

#### 3.3.1. Troubleshooting InfluxDB host service

Use SSM or SSH to connect into the EC2 instance hosting InfluxDB.

- See the results of SSM commands of Influx stack in cdk. In this setup ssm commands are those that can access the internet, update system, install packages etc.
```
sudo tail -n 300 /var/log/amazon/ssm/amazon-ssm-agent.log
```
- See the resuls of userdata commands of Influx stack in cdk. This is the normal shell and contains all the commands that do not require internet access.
```
sudo tail -n 300 /var/log/cloud-init-output.log
```

### 3.4. CloudFront stack

The stack to inlude a Cloudfront is an experimental layer to this system which requires to deploy `Dashboard` (or at least the Client side of it) statically out of an S3 bucket. This is not currently activated but the required stack goes along in the monorepo for further experiments. Importantly CloudFront requires its ACM Certificate to be issued against `us-east-1` region.

## 4. Alternatively provision the backend only

A much sleeker and cost-effective version of the app would be to access the data using InfluxDB's embedded `Data Explorer UI`. (Alternatively use [Grafana OSS](https://grafana.com/oss/grafana/?plcmt=oss-nav) with a read tokens). This would deploy everyhting up to InfluxDB so VPC, Kinesis upstream, Ingest, Ripples, InfluxDB and a means to access the data securely, eg. via an ALB or Bastion. (Only none of the API Gateway, Lambdas, Kinesis downstream, ALBs, Backend, Dashboard, CloudFront, ACM Certifications etc. are deployed.)

### 4.1. Access InfluxDB from your own computer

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

The CDK stacks also need two EC2 key pairs, named in `KEY_NAME_BASTION` and `KEY_NAME_INFLUXDB`. In a new account, create each one:

```bash
(umask 077; aws ec2 create-key-pair --key-name <name> --query KeyMaterial --output text > ~/.ssh/<name>.pem)
```

The tunnel does not use them. Keep the InfluxDB one for logging in to that machine, with `portNumber=22,localPortNumber=2222` in the command above and then `ssh -p 2222 -i ~/.ssh/<name>.pem ec2-user@localhost`.
