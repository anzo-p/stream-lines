import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { companyShareCountsKey } from '../lake/schema-lookups';
import { defineEcsWorkload, runAsEcsService } from './ecs-workload';

/*
  This deployment of Gather service runs as long running ECS Service
  - Scheduled by Spring Boot
  - Lower hardware specs
  - Still higher costs
  - Runs HTTP server and eg. serves the top traders to Ingest
*/

export type GatherStackProps = cdk.NestedStackProps & {
  appBucket: s3.IBucket;
  desiredCount: number;
  ecsCluster: ecs.ICluster;
  gatherDynamoDbTable: string;
  influxBucketMarketDataHistorical: string;
  influxOrg: string;
  influxUrl: string;
  port: number;
  runAsOndemand: boolean;
  securityGroup: ec2.ISecurityGroup;
  springProfile: string;
};

export class GatherStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: GatherStackProps) {
    super(scope, id, props);

    const {
      appBucket,
      desiredCount,
      ecsCluster,
      gatherDynamoDbTable,
      influxBucketMarketDataHistorical,
      influxOrg,
      influxUrl,
      port,
      runAsOndemand,
      securityGroup,
      springProfile
    } = props;

    const gather = defineEcsWorkload(this, {
      cpu: 512,
      environment: {
        GATHER_DYNAMODB_TABLE_NAME: gatherDynamoDbTable,
        INFLUXDB_BUCKET_MARKET_DATA_HISTORICAL: influxBucketMarketDataHistorical,
        INFLUXDB_ORG: influxOrg,
        INFLUXDB_URL: influxUrl,
        S3_DATA_BUCKET: appBucket.bucketName,
        SPRING_PROFILES_ACTIVE: springProfile
      },
      memoryLimitMiB: 1024,
      port,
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

    runAsEcsService(this, gather, {
      cloudMapName: 'gather',
      desiredCount,
      ecsCluster,
      enableExecuteCommand: true,
      runAsOndemand,
      securityGroup
    });
  }
}
