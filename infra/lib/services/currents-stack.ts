import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { defineEcsWorkload, runAsEcsService } from './ecs-workload';

export type CurrentsStackProps = cdk.NestedStackProps & {
  desiredCount: number;
  ecsCluster: ecs.ICluster;
  executionRole: iam.IRole;
  flinkBucketName: string;
  influxBucketMarketDataHistorical: string;
  influxMeasurement: string;
  influxOrg: string;
  influxUrl: string;
  runAsOndemand: boolean;
  securityGroup: ec2.ISecurityGroup;
};

export class CurrentsStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: CurrentsStackProps) {
    super(scope, id, props);

    const {
      desiredCount,
      ecsCluster,
      executionRole,
      flinkBucketName,
      influxBucketMarketDataHistorical,
      influxMeasurement,
      influxOrg,
      influxUrl,
      runAsOndemand = false,
      securityGroup
    } = props;

    const currents = defineEcsWorkload(this, {
      cpu: 512,
      environment: {
        CHECKPOINT_PATH: `s3://${flinkBucketName}/checkpoints`,
        INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL: influxBucketMarketDataHistorical,
        INFLUXDB_CONSUME_MEASURE: influxMeasurement,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_URL: influxUrl,
        JAVA_TOOL_OPTIONS: [
          '--add-opens=java.base/java.lang=ALL-UNNAMED',
          '--add-opens=java.base/java.math=ALL-UNNAMED',
          '--add-opens=java.base/java.time=ALL-UNNAMED',
          '--add-opens=java.base/java.util=ALL-UNNAMED'
        ].join(' ')
      },
      executionRole,
      memoryLimitMiB: 1024,
      readableSecrets: [{ id: 'InfluxHistoricalReadWrite', name: 'prod/influxdb/market-data-historical/read-write' }],
      serviceName: 'Currents'
    });

    s3.Bucket.fromBucketName(this, 'CurrentsFlinkBucket', flinkBucketName).grantReadWrite(currents.taskRole);

    runAsEcsService(this, currents, { desiredCount, ecsCluster, runAsOndemand, securityGroup });
  }
}
