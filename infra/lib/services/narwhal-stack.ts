import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { defineEcsWorkload, runOnSchedules } from './ecs-workload';

export type NarwhalStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  drawdownModelsLatestDirname: string;
  drawdownModelsRunsDirname: string;
  drawdownTrainingDataDirname: string;
  ecsCluster: ecs.ICluster;
  executionRole: iam.IRole;
  influxBucketMarketDataHistorical: string;
  influxBucketMarketDataRealtime: string;
  influxBucketTrainingData: string;
  influxOrg: string;
  influxUrl: string;
  serviceSecurityGroup: ec2.ISecurityGroup;
};

const narwhalJobSchedule: Record<string, scheduler.ScheduleExpression> = {
  weekdaily_training_job: scheduler.ScheduleExpression.cron({
    weekDay: 'MON-FRI',
    hour: '12-16/4',
    minute: '20', // good if gather ready with new data
    timeZone: cdk.TimeZone.AMERICA_NEW_YORK
  }),
  weekdaily_intraday_prediction_job: scheduler.ScheduleExpression.cron({
    weekDay: 'MON-FRI',
    hour: '12-16/4',
    minute: '40', // good if training job is completed
    timeZone: cdk.TimeZone.AMERICA_NEW_YORK
  })
};

export class NarwhalStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: NarwhalStackProps) {
    super(scope, id, props);

    const {
      appBucket,
      drawdownModelsLatestDirname,
      drawdownModelsRunsDirname,
      drawdownTrainingDataDirname,
      ecsCluster,
      executionRole,
      influxBucketMarketDataHistorical,
      influxBucketMarketDataRealtime,
      influxBucketTrainingData,
      influxOrg,
      influxUrl,
      serviceSecurityGroup
    } = props;

    const narwhal = defineEcsWorkload(this, {
      command: ['python', '-m', 'narwhal.scheduler'],
      cpu: 256,
      environment: {
        AWS_REGION: cdk.Stack.of(this).region,
        INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL: influxBucketMarketDataHistorical,
        INFLUXDB_BUCKET_MARKET_DATA_REALTIME: influxBucketMarketDataRealtime,
        INFLUXDB_BUCKET_TRAINING_DATA: influxBucketTrainingData,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_URL: influxUrl,
        S3_DATA_BUCKET: appBucket.bucketName,
        S3_MODELS_LATEST_KEY: `${drawdownModelsLatestDirname}`,
        S3_MODELS_RUNS_KEY: `${drawdownModelsRunsDirname}`,
        S3_TRAINING_KEY: `${drawdownTrainingDataDirname}`
      },
      executionRole,
      memoryLimitMiB: 512,
      readableSecrets: [
        { id: 'InfluxHistoricalRead', name: 'prod/influxdb/market-data-historical/read' },
        { id: 'InfluxRealtimeRead', name: 'prod/influxdb/market-data-realtime/read' },
        { id: 'InfluxTrainingWrite', name: 'prod/influxdb/training-data/read-write' }
      ],
      serviceName: 'Narwhal'
    });
    narwhal.taskRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName('AmazonSSMManagedInstanceCore'));

    [`${drawdownModelsLatestDirname}/*`, `${drawdownModelsRunsDirname}/*`].forEach((path) => {
      appBucket.grantRead(narwhal.taskRole, path);
    });
    appBucket.grantPut(narwhal.taskRole, `${drawdownTrainingDataDirname}/*`);

    runOnSchedules(this, narwhal, {
      ecsCluster,
      scheduledRuns: Object.entries(narwhalJobSchedule).map(([jobName, schedule]) => ({
        environmentOverride: { SCHEDULED_JOB_NAME: jobName },
        jobName,
        schedule
      })),
      securityGroup: serviceSecurityGroup
    });
  }
}
