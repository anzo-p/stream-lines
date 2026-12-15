import * as cdk from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';
import { defineEcsWorkload, runAsEcsService } from './ecs-workload';

/*
  This deployment of Gather service runs as long running ECS Service
  - Scheduled by Spring Boot
  - Lower hardware specs
  - Still higher costs
  - Runs HTTP server and eg. serves the top traders to Ingest
*/

export type GatherStackProps = cdk.NestedStackProps & {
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
      desiredCount,
      ecsCluster,
      gatherDynamoDbTable,
      influxBucketMarketDataHistorical,
      influxOrg,
      influxUrl,
      port,
      runAsOndemand = false,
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
        SPRING_PROFILES_ACTIVE: springProfile
      },
      memoryLimitMiB: 1024,
      port,
      readableSecrets: [
        { id: 'AlpacaSecret', name: 'prod/alpaca/api' },
        { id: 'FredSecret', name: 'prod/fred/api' },
        { id: 'GatherSharedSecret', name: 'prod/internal/shared-secret' },
        { id: 'InfluxHistoricalReadWrite', name: 'prod/influxdb/market-data-historical/read-write' }
      ],
      serviceName: 'Gather'
    });

    dynamodb.Table.fromTableName(this, 'GatherTable', gatherDynamoDbTable).grantReadWriteData(gather.taskRole);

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
