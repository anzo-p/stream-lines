import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kinesis from 'aws-cdk-lib/aws-kinesis';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { defineEcsWorkload, runAsEcsService } from './ecs-workload';

export type RipplesStackProps = cdk.StackProps & {
  desiredCount: number;
  ecsCluster: ecs.ICluster;
  executionRole: iam.IRole;
  flinkBucketName: string;
  influxBucketMarketDataRealtime: string;
  influxOrg: string;
  influxUrl: string;
  kinesisMarketDataUpstream: kinesis.IStream;
  runAsOndemand?: boolean;
  securityGroup: ec2.ISecurityGroup;
};

export class RipplesStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: RipplesStackProps) {
    super(scope, id, props);

    const {
      desiredCount,
      ecsCluster,
      executionRole,
      flinkBucketName,
      influxBucketMarketDataRealtime,
      influxOrg,
      influxUrl,
      kinesisMarketDataUpstream,
      runAsOndemand = false,
      securityGroup
    } = props;

    const ripples = defineEcsWorkload(this, {
      cpu: 512,
      environment: {
        CHECKPOINT_PATH: `s3://${flinkBucketName}/checkpoints`,
        INFLUXDB_BUCKET_MARKET_DATA_REALTIME: influxBucketMarketDataRealtime,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_URL: influxUrl,
        KINESIS_UPSTREAM_NAME: kinesisMarketDataUpstream.streamName,
        JAVA_TOOL_OPTIONS: [
          '--add-opens=java.base/java.lang=ALL-UNNAMED',
          '--add-opens=java.base/java.math=ALL-UNNAMED',
          '--add-opens=java.base/java.time=ALL-UNNAMED',
          '--add-opens=java.base/java.util=ALL-UNNAMED'
        ].join(' ')
      },
      executionRole,
      memoryLimitMiB: 1024,
      readableSecrets: [{ id: 'InfluxRealtimeWrite', name: 'prod/influxdb/market-data-realtime/write' }],
      serviceName: 'Ripples'
    });

    s3.Bucket.fromBucketName(this, 'RipplesFlinkBucket', flinkBucketName).grantReadWrite(ripples.taskRole);
    kinesisMarketDataUpstream.grantRead(ripples.taskRole);

    runAsEcsService(this, ripples, { desiredCount, ecsCluster, runAsOndemand, securityGroup });
  }
}
