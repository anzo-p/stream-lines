import * as cdk from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';

export type GitHubStackProps = cdk.StackProps & {
  branch: string;
  repository: string;
};

/*
  Lets GitHub Actions log in to AWS without stored keys.
  A stack of its own, so that it stays when the others are removed.
*/
export class GitHubStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props: GitHubStackProps) {
    super(scope, id, props);

    const { branch, repository } = props;
    const issuer = 'token.actions.githubusercontent.com';
    const audience = 'sts.amazonaws.com';

    const provider = new iam.OidcProviderNative(this, 'GitHubOidcProvider', {
      clientIds: [audience],
      url: `https://${issuer}`
    });

    // Without the sub condition any repository on GitHub could use this role.
    const role = new iam.Role(this, 'GitHubActionsRole', {
      assumedBy: new iam.WebIdentityPrincipal(provider.oidcProviderArn, {
        StringEquals: {
          [`${issuer}:aud`]: audience,
          [`${issuer}:sub`]: `repo:${repository}:ref:refs/heads/${branch}`
        }
      }),
      description: `GitHub Actions on ${branch} of ${repository}`,
      maxSessionDuration: cdk.Duration.hours(1)
    });

    const statements: iam.PolicyStatementProps[] = [
      {
        actions: ['ecr:GetAuthorizationToken'],
        resources: ['*'],
        sid: 'LogInToEcr',
      },
      {
        actions: [
          'ecr:BatchCheckLayerAvailability',
          'ecr:BatchGetImage',
          'ecr:CompleteLayerUpload',
          'ecr:GetDownloadUrlForLayer',
          'ecr:InitiateLayerUpload',
          'ecr:PutImage',
          'ecr:UploadLayerPart'
        ],
        resources: [this.formatArn({ service: 'ecr', resource: 'repository', resourceName: 'stream-lines-*' })],
        sid: 'UploadImages',
      },
      {
        actions: ['ecs:ListClusters', 'ecs:ListServices'],
        resources: ['*'],
        sid: 'FindServices',
      },
      {
        actions: ['ecs:UpdateService'],
        resources: [this.formatArn({ service: 'ecs', resource: 'service', resourceName: 'StreamLines-*/*' })],
        sid: 'RestartServices',
      }
    ];
    for (const statement of statements) {
      role.addToPolicy(new iam.PolicyStatement(statement));
    }

    new cdk.CfnOutput(this, 'GitHubActionsRoleArn', { value: role.roleArn });
  }
}
