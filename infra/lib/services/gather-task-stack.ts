import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import { Construct } from 'constructs';
import { defineEcsWorkload, runOnSchedules } from './ecs-workload';

/*
  This deployment of Gather service runs as ECS Task
  - Scheduled by AWS EventBridge Scheduler instead of Spring Boot Scheduler
  - Runs on higher hardware specs
  - Still lower cost
  - Ideal for IndexProcessor redo upon stock splits and merges
  - Does not run HTTP server and cannot serve top traders to Ingest
*/

export type GatherTaskStackProps = cdk.NestedStackProps & {
  ecsCluster: ecs.ICluster;
  executionRole: iam.IRole;
  gatherDynamoDbTable: string;
  influxBucketMarketDataHistorical: string;
  influxOrg: string;
  influxUrl: string;
  securityGroup: ec2.ISecurityGroup;
  springProfile: string;
};

export class GatherTaskStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: GatherTaskStackProps) {
    super(scope, id, props);

    const {
      ecsCluster,
      executionRole,
      gatherDynamoDbTable,
      influxBucketMarketDataHistorical,
      influxOrg,
      influxUrl,
      securityGroup,
      springProfile
    } = props;

    const gather = defineEcsWorkload(this, {
      cpu: 2048,
      environment: {
        GATHER_DYNAMODB_TABLE_NAME: gatherDynamoDbTable,
        INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL: influxBucketMarketDataHistorical,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_URL: influxUrl,
        SPRING_MAIN_WEB_APPLICATION_TYPE: 'none',
        SPRING_PROFILES_ACTIVE: `${springProfile},batch`
      },
      executionRole,
      constructIdPrefix: 'GatherTask',
      memoryLimitMiB: 4096,
      readableSecrets: [
        { id: 'AlpacaSecret', name: 'prod/alpaca/api' },
        { id: 'FredSecret', name: 'prod/fred/api' },
        { id: 'GatherSharedSecret', name: 'prod/internal/shared-secret' },
        { id: 'InfluxHistoricalReadWrite', name: 'prod/influxdb/market-data-historical/read-write' }
      ],
      serviceName: 'Gather'
    });
    gather.taskRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName('AmazonSSMManagedInstanceCore'));

    dynamodb.Table.fromTableName(this, 'GatherTable', gatherDynamoDbTable).grantReadWriteData(gather.taskRole);

    runOnSchedules(this, gather, {
      ecsCluster,
      scheduledRuns: [
        {
          environmentOverride: { GATHER_JOB_NAME: 'fetch_and_process_index' },
          jobName: 'gather_job',
          schedule: scheduler.ScheduleExpression.cron({
            weekDay: 'MON-FRI',
            hour: '8-16/2',
            minute: '5',
            timeZone: cdk.TimeZone.AMERICA_NEW_YORK
          })
        }
      ],
      securityGroup
    });
  }
}
