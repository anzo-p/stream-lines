import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { companyShareCountsKey } from '../lake/schema-lookups';
import { defineEcsWorkload, runOnSchedules } from './ecs-workload';
import { gatherSchedules } from './schedules';

/*
  This deployment of Gather service runs as ECS Task
  - Scheduled by AWS EventBridge Scheduler instead of Spring Boot Scheduler
  - Runs on higher hardware specs
  - Still lower cost
  - Ideal for IndexProcessor redo upon stock splits and merges
  - Does not run HTTP server and cannot serve top traders to Ingest
*/

export type GatherTaskStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  ecsCluster: ecs.ICluster;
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
      appBucket,
      ecsCluster,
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
        S3_DATA_BUCKET: appBucket.bucketName,
        SPRING_MAIN_WEB_APPLICATION_TYPE: 'none',
        SPRING_PROFILES_ACTIVE: `${springProfile},batch`
      },
      constructIdPrefix: 'GatherTask',
      memoryLimitMiB: 4096,
      readableParameterPaths: [
        '/prod/alpaca/',
        '/prod/fred/',
        '/prod/influxdb/market-data-historical/',
        '/prod/internal/'
      ],
      serviceName: 'Gather'
    });

    dynamodb.Table.fromTableName(this, 'GatherTable', gatherDynamoDbTable).grantReadWriteData(gather.taskRole);
    appBucket.grantRead(gather.taskRole, companyShareCountsKey);

    const fetchAndProcessIndex = { GATHER_JOB_NAME: 'fetch_and_process_index' };
    runOnSchedules(this, gather, {
      ecsCluster,
      scheduledRuns: [
        {
          environmentOverride: fetchAndProcessIndex,
          jobName: 'gather_job',
          schedule: gatherSchedules.everySecondHour
        },
        {
          environmentOverride: fetchAndProcessIndex,
          jobName: 'gather_job_after_open',
          schedule: gatherSchedules.afterTheOpen
        }
      ],
      securityGroup
    });
  }
}
