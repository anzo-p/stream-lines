import * as cdk from 'aws-cdk-lib';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import { Construct } from 'constructs';
import { LakeStack } from '../lake/main-stack';
import { companyShareCountsKey } from '../lake/schema-lookups';
import { defineEcsWorkload, runOnSchedules } from './ecs-workload';

export type BeaconsStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  ecsCluster: ecs.ICluster;
  lake: LakeStack;
  securityGroup: ec2.ISecurityGroup;
};

// RAW_PREFIX in beacons/src/beacons/__main__.py
const alphaVantageRepliesPrefix = 'alphavantage';

// Once a day, as the Alpha Vantage free tier allows 25 calls a day. Late, so that the day's deploy is likely up.
const fetchSchedule = scheduler.ScheduleExpression.cron({
  hour: '15',
  minute: '30',
  timeZone: cdk.TimeZone.AMERICA_NEW_YORK
});

export class BeaconsStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: BeaconsStackProps) {
    super(scope, id, props);

    const { appBucket, ecsCluster, lake, securityGroup } = props;

    const beacons = defineEcsWorkload(this, {
      cpu: 256,
      environment: { S3_DATA_BUCKET: appBucket.bucketName },
      memoryLimitMiB: 512,
      readableParameters: [{ id: 'AlphaVantageApiKey', name: '/prod/alpha-vantage/api-key' }],
      serviceName: 'Beacons'
    });

    const tables = lake.tablesOwnedBy('beacons');
    for (const path of [alphaVantageRepliesPrefix, ...tables.map(({ name }) => `${lake.parquetPrefix}/${name}`)]) {
      appBucket.grantRead(beacons.taskRole, `${path}/*`);
      appBucket.grantPut(beacons.taskRole, `${path}/*`);
    }
    appBucket.grantPut(beacons.taskRole, companyShareCountsKey);
    beacons.taskRole.addToPolicy(
      new iam.PolicyStatement({
        actions: ['glue:GetTable', 'glue:CreateTable', 'glue:UpdateTable'],
        resources: [
          this.formatArn({ service: 'glue', resource: 'catalog' }),
          this.formatArn({ service: 'glue', resource: 'database', resourceName: lake.databaseName }),
          ...tables.map(({ name }) =>
            this.formatArn({ service: 'glue', resource: 'table', resourceName: `${lake.databaseName}/${name}` })
          )
        ]
      })
    );

    runOnSchedules(this, beacons, {
      ecsCluster,
      scheduledRuns: [{ jobName: 'daily_fetch', schedule: fetchSchedule }],
      securityGroup
    });
  }
}
