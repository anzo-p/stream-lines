import * as cdk from 'aws-cdk-lib';
import * as kinesis from 'aws-cdk-lib/aws-kinesis';
import { Construct } from 'constructs';

export type KinesisStreamsStackProps = cdk.NestedStackProps & {
  marketDataUpstreamName: string;
};

export class KinesisStreamsStack extends cdk.NestedStack {
  readonly marketDataUpstream: cdk.aws_kinesis.Stream;

  constructor(scope: Construct, id: string, props: KinesisStreamsStackProps) {
    super(scope, id, props);

    this.marketDataUpstream = new kinesis.Stream(this, 'MarketDataUpStream', {
      removalPolicy: cdk.RemovalPolicy.DESTROY,
      retentionPeriod: cdk.Duration.hours(24),
      shardCount: 1,
      streamName: props.marketDataUpstreamName
    });
  }
}
