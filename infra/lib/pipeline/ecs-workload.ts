import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecr from 'aws-cdk-lib/aws-ecr';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import * as schedulerTargets from 'aws-cdk-lib/aws-scheduler-targets';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import * as servicediscovery from 'aws-cdk-lib/aws-servicediscovery';
import * as ssm from 'aws-cdk-lib/aws-ssm';
import { Construct } from 'constructs';

export type ReadableSecret = { id: string; name: string };

export type EcsWorkloadProps = {
  cpu: number;
  cpuArchitecture?: ecs.CpuArchitecture;
  environment: Record<string, string>;
  constructIdPrefix?: string;
  memoryLimitMiB: number;
  port?: number;
  readableParameterPaths?: string[];
  readableParameters?: ReadableSecret[];
  readableSecrets?: ReadableSecret[];
  serviceName: string;
};

export type EcsWorkload = {
  containerName: string;
  constructIdPrefix: string;
  taskDefinition: ecs.FargateTaskDefinition;
  taskRole: iam.Role;
};

export function defineEcsWorkload(scope: Construct, props: EcsWorkloadProps): EcsWorkload {
  const {
    cpu,
    cpuArchitecture = ecs.CpuArchitecture.ARM64,
    environment,
    memoryLimitMiB,
    port,
    readableParameterPaths = [],
    readableParameters = [],
    readableSecrets = [],
    serviceName
  } = props;
  const constructIdPrefix = props.constructIdPrefix ?? serviceName;
  const lowercaseName = serviceName.toLowerCase();

  const taskRole = new iam.Role(scope, `${constructIdPrefix}TaskRole`, {
    assumedBy: new iam.ServicePrincipal('ecs-tasks.amazonaws.com')
  });

  if (readableParameterPaths.length > 0) {
    taskRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['ssm:GetParametersByPath'],
        resources: readableParameterPaths.flatMap((path) => {
          const pathArn = cdk.Stack.of(scope).formatArn({
            resource: 'parameter',
            resourceName: path.replace(/^\/|\/$/g, ''),
            service: 'ssm'
          });
          return [pathArn, `${pathArn}/*`];
        })
      })
    );
  }
  for (const { id, name } of readableParameters) {
    ssm.StringParameter.fromSecureStringParameterAttributes(scope, constructIdPrefix + id, {
      parameterName: name
    }).grantRead(taskRole);
  }
  for (const { id, name } of readableSecrets) {
    secretsmanager.Secret.fromSecretNameV2(scope, constructIdPrefix + id, name).grantRead(taskRole);
  }

  const taskDefinition = new ecs.FargateTaskDefinition(scope, `${constructIdPrefix}TaskDefinition`, {
    cpu,
    family: `${constructIdPrefix}TaskDefinition`,
    memoryLimitMiB,
    runtimePlatform: {
      cpuArchitecture,
      operatingSystemFamily: ecs.OperatingSystemFamily.LINUX
    },
    taskRole
  });

  const logGroup = new logs.LogGroup(scope, `${constructIdPrefix}LogGroup`, {
    removalPolicy: cdk.RemovalPolicy.DESTROY,
    retention: logs.RetentionDays.ONE_WEEK
  });

  const ecrRepository = ecr.Repository.fromRepositoryName(
    scope,
    `${constructIdPrefix}EcrRepository`,
    `stream-lines-${lowercaseName}`
  );

  const containerName = `${serviceName}Container`;
  taskDefinition.addContainer(containerName, {
    cpu,
    environment,
    image: ecs.ContainerImage.fromEcrRepository(ecrRepository, 'latest'),
    logging: ecs.LogDrivers.awsLogs({ logGroup, streamPrefix: lowercaseName }),
    memoryLimitMiB,
    portMappings: port === undefined ? undefined : [{ containerPort: port, protocol: ecs.Protocol.TCP }]
  });

  return { containerName, constructIdPrefix, taskDefinition, taskRole };
}

export type EcsServiceProps = {
  cloudMapName?: string;
  desiredCount: number;
  ecsCluster: ecs.ICluster;
  enableExecuteCommand?: boolean;
  runAsOndemand: boolean;
  securityGroup: ec2.ISecurityGroup;
};

const keepTheOldTaskUntilTheNewOneRuns = 100;

export function runAsEcsService(scope: Construct, workload: EcsWorkload, props: EcsServiceProps): ecs.FargateService {
  const { cloudMapName, desiredCount, ecsCluster, enableExecuteCommand, runAsOndemand, securityGroup } = props;

  return new ecs.FargateService(scope, `${workload.constructIdPrefix}EcsService`, {
    assignPublicIp: false,
    capacityProviderStrategies: [{ capacityProvider: runAsOndemand ? 'FARGATE' : 'FARGATE_SPOT', weight: 1 }],
    circuitBreaker: { rollback: true },
    cloudMapOptions:
      cloudMapName === undefined
        ? undefined
        : {
            dnsRecordType: servicediscovery.DnsRecordType.A,
            dnsTtl: cdk.Duration.seconds(30),
            name: cloudMapName
          },
    cluster: ecsCluster,
    desiredCount,
    enableExecuteCommand,
    minHealthyPercent: keepTheOldTaskUntilTheNewOneRuns,
    securityGroups: [securityGroup],
    taskDefinition: workload.taskDefinition,
    vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS }
  });
}

export type ScheduledRun = {
  commandOverride?: string[];
  environmentOverride?: Record<string, string>;
  jobName: string;
  schedule: scheduler.ScheduleExpression;
};

export type EcsSchedulesProps = {
  ecsCluster: ecs.ICluster;
  scheduledRuns: ScheduledRun[];
  securityGroup: ec2.ISecurityGroup;
};

export function runOnSchedules(scope: Construct, workload: EcsWorkload, props: EcsSchedulesProps): void {
  const { ecsCluster, scheduledRuns, securityGroup } = props;

  for (const { commandOverride, environmentOverride = {}, jobName, schedule } of scheduledRuns) {
    new scheduler.Schedule(scope, `${workload.constructIdPrefix}Schedule-${jobName}`, {
      schedule,
      target: new schedulerTargets.EcsRunFargateTask(ecsCluster, {
        input: scheduler.ScheduleTargetInput.fromObject({
          containerOverrides: [
            {
              command: commandOverride,
              environment: Object.entries(environmentOverride).map(([name, value]) => ({ name, value })),
              name: workload.containerName
            }
          ]
        }),
        securityGroups: [securityGroup],
        taskDefinition: workload.taskDefinition,
        vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS }
      })
    });
  }
}
