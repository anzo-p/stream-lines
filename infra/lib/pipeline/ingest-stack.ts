import * as cdk from 'aws-cdk-lib';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as kinesis from 'aws-cdk-lib/aws-kinesis';
import { Construct } from 'constructs';
import { defineEcsWorkload, runAsEcsService } from './ecs-workload';

export type IngestStackProps = cdk.NestedStackProps & {
  desiredCount: number;
  ecsCluster: ecs.ICluster;
  kinesisMarketDataUpstream: kinesis.IStream;
  maxTickerCount: string;
  maxWebsocketReadsPerSec: string;
  runAsOndemand: boolean;
  securityGroup: ec2.ISecurityGroup;
  tickersOverride: string;
  topTickersApi: string;
};

export class IngestStack extends cdk.NestedStack {
  constructor(scope: Construct, id: string, props: IngestStackProps) {
    super(scope, id, props);

    const {
      desiredCount,
      ecsCluster,
      kinesisMarketDataUpstream,
      maxTickerCount,
      maxWebsocketReadsPerSec,
      runAsOndemand,
      securityGroup,
      tickersOverride,
      topTickersApi
    } = props;

    const ingest = defineEcsWorkload(this, {
      cpu: 256,
      cpuArchitecture: ecs.CpuArchitecture.X86_64,
      environment: {
        KINESIS_UPSTREAM_NAME: kinesisMarketDataUpstream.streamName,
        MAX_TICKER_COUNT: maxTickerCount,
        MAX_WS_READS_PER_SEC: maxWebsocketReadsPerSec,
        TICKERS_OVERRIDE: tickersOverride,
        TOP_TICKERS_API: topTickersApi
      },
      memoryLimitMiB: 512,
      readableParameters: [
        { id: 'AlpacaApiKey', name: '/prod/alpaca/api-key' },
        { id: 'AlpacaApiSecret', name: '/prod/alpaca/api-secret' },
        { id: 'GatherSharedSecret', name: '/prod/internal/shared-secret' }
      ],
      serviceName: 'Ingest'
    });

    kinesisMarketDataUpstream.grantReadWrite(ingest.taskRole);

    runAsEcsService(this, ingest, { desiredCount, ecsCluster, runAsOndemand, securityGroup });
  }
}
