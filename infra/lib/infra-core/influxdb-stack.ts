import * as cdk from 'aws-cdk-lib';
import * as cloudmap from 'aws-cdk-lib/aws-servicediscovery';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import { Construct } from 'constructs';

export type InfluxDbStackProps = cdk.NestedStackProps & {
  ecsCluster: ecs.Cluster;
  initBucket: string;
  initMode: string;
  initOrg: string;
  initRetention: string;
  initUsername: string;
  keyPairName: string;
  machineImage: ec2.IMachineImage;
  port: number;
  securityGroup: ec2.ISecurityGroup;
  volumeId: string;
  vpc: ec2.IVpc;
};

const initAdminTokenParameterName = '/prod/influxdb/admin-token/init';
const initPasswordParameterName = '/prod/influxdb/admin-password/init';
const unhealthyMinutesBeforeRestart = 5;

export class InfluxDbStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: InfluxDbStackProps) {
    super(scope, id, props);

    const { ecsCluster, keyPairName, machineImage, port, securityGroup, volumeId, vpc } = props;
    const { account, region } = cdk.Stack.of(this);
    const registry = `${account}.dkr.ecr.${region}.amazonaws.com`;
    const imageRepository = ecr.Repository.fromRepositoryName(this, 'InfluxDbRepository', 'stream-lines-influxdb');

    const influxDbInstance = new ec2.Instance(this, 'InfluxDbEc2Instance', {
      availabilityZone: 'eu-north-1a', // same as the data volume
      instanceType: new ec2.InstanceType('t4g.medium'),
      keyPair: ec2.KeyPair.fromKeyPairName(this, 'InfluxKeyPair', keyPairName),
      machineImage,
      securityGroup,
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED }
    });

    imageRepository.grantPull(influxDbInstance.role);
    [
      { id: 'InitAdminTokenParameter', name: initAdminTokenParameterName },
      { id: 'InitPasswordParameter', name: initPasswordParameterName }
    ].forEach(({ id, name }) => {
      ssm.StringParameter.fromSecureStringParameterAttributes(this, id, { parameterName: name }).grantRead(
        influxDbInstance.role
      );
    });

    influxDbInstance.addUserData(
      startScript({ ...props, image: `${registry}/${imageRepository.repositoryName}:latest`, region, registry })
    );

    new ec2.CfnVolumeAttachment(this, 'InfluxDataAttachment', {
      device: '/dev/xvdf',
      instanceId: influxDbInstance.instanceId,
      volumeId
    });

    const namespace = ecsCluster.defaultCloudMapNamespace;
    if (!namespace) {
      throw new Error('Cluster has no default Cloud Map namespace');
    }

    const influxDiscoveryService = new cloudmap.Service(this, 'InfluxDbDiscoveryService', {
      dnsTtl: cdk.Duration.seconds(30),
      dnsRecordType: cloudmap.DnsRecordType.A,
      name: 'influxdb',
      namespace
    });

    new cloudmap.IpInstance(this, 'InfluxDbInstance', {
      ipv4: influxDbInstance.instancePrivateIp,
      port,
      service: influxDiscoveryService
    });
  }
}

type StartScriptArgs = InfluxDbStackProps & { image: string; region: string; registry: string };

function startScript(args: StartScriptArgs): string {
  const { image, initBucket, initMode, initOrg, initRetention, initUsername, port, region, registry } = args;
  const readParameter = (name: string) =>
    `aws ssm get-parameter --region ${region} --name ${name} --with-decryption --query Parameter.Value --output text`;

  return `
set -euo pipefail

DEVICE=/dev/xvdf
MOUNT_POINT=/mnt/influxdb-data

echo "Waiting for the data volume $DEVICE"
for _ in {1..30}; do
  [ -b "$DEVICE" ] && break
  sleep 5
done
[ -b "$DEVICE" ] || { echo "$DEVICE not found" >&2; exit 1; }

echo "Mounting the data volume"
blkid "$DEVICE" > /dev/null || mkfs -t xfs "$DEVICE"
mkdir -p "$MOUNT_POINT"
mount "$DEVICE" "$MOUNT_POINT"
grep -q "$MOUNT_POINT" /etc/fstab || echo "UUID=$(blkid -s UUID -o value "$DEVICE") $MOUNT_POINT xfs defaults,nofail 0 2" >> /etc/fstab

echo "Installing Docker"
dnf install -y docker
systemctl enable --now docker
usermod -aG docker ec2-user

echo "Pulling InfluxDB"
aws ecr get-login-password --region ${region} | docker login --username AWS --password-stdin ${registry}
docker pull ${image}

echo "Starting InfluxDB"
INIT_ADMIN_TOKEN="$(${readParameter(initAdminTokenParameterName)})"
INIT_PASSWORD="$(${readParameter(initPasswordParameterName)})"
docker run -d --restart=always --name influxdb \\
  -p ${port}:8086 \\
  -v "$MOUNT_POINT":/var/lib/influxdb2 \\
  -e DOCKER_INFLUXDB_INIT_MODE=${initMode} \\
  -e DOCKER_INFLUXDB_INIT_USERNAME=${initUsername} \\
  -e DOCKER_INFLUXDB_INIT_PASSWORD="$INIT_PASSWORD" \\
  -e DOCKER_INFLUXDB_INIT_ORG=${initOrg} \\
  -e DOCKER_INFLUXDB_INIT_BUCKET=${initBucket} \\
  -e DOCKER_INFLUXDB_INIT_RETENTION=${initRetention} \\
  -e DOCKER_INFLUXDB_INIT_ADMIN_TOKEN="$INIT_ADMIN_TOKEN" \\
  ${image}
unset INIT_ADMIN_TOKEN INIT_PASSWORD

echo "Installing the watchdog"
cat > /usr/local/bin/influxdb-watchdog <<'SCRIPT'
#!/bin/bash
FAILURES_FILE=/run/influxdb-watchdog-failures
if curl -sf --max-time 10 http://localhost:${port}/health > /dev/null; then
  rm -f "$FAILURES_FILE"
  exit 0
fi
FAILURES=$(( $(cat "$FAILURES_FILE" 2> /dev/null || echo 0) + 1 ))
echo "$FAILURES" > "$FAILURES_FILE"
echo "Health check failed, $FAILURES in a row"
if [ "$FAILURES" -ge ${unhealthyMinutesBeforeRestart} ]; then
  echo "Restarting InfluxDB"
  docker restart influxdb
  rm -f "$FAILURES_FILE"
fi
SCRIPT
chmod +x /usr/local/bin/influxdb-watchdog

cat > /etc/systemd/system/influxdb-watchdog.service <<'UNIT'
[Unit]
Description=Restart InfluxDB when its health check keeps failing
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/influxdb-watchdog
UNIT

cat > /etc/systemd/system/influxdb-watchdog.timer <<'UNIT'
[Unit]
Description=Run the InfluxDB watchdog every minute

[Timer]
OnBootSec=5min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now influxdb-watchdog.timer

echo "InfluxDB started"
`;
}
