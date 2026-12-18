import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { BrookSettings } from '../settings';

export interface TokenIssuer {
  clientId: string;
  issuer: string;
}

export interface SignIn {
  clientId: string;
  domainName: string;
  scopes: string;
  url: string;
}

const cdkRequiresPasswordSignIn = true;
const devServer = 'http://localhost:5173/';
const previewServer = 'http://localhost:4173/';
const timeToFetchTheCodeFromEmail = cdk.Duration.minutes(10);

export function addAuth(stack: cdk.Stack, settings: BrookSettings): { tokens: TokenIssuer; signIn: SignIn } {
  const users = new cognito.UserPool(stack, 'Users', {
    accountRecovery: cognito.AccountRecovery.NONE,
    deletionProtection: true,
    email: cognito.UserPoolEmail.withSES({
      fromEmail: settings.signInCodesFrom,
      fromName: 'Bridge',
      sesVerifiedDomain: settings.hostedZoneName
    }),
    featurePlan: cognito.FeaturePlan.ESSENTIALS,
    mfa: cognito.Mfa.OFF,
    removalPolicy: cdk.RemovalPolicy.RETAIN,
    selfSignUpEnabled: false,
    signInAliases: { email: true },
    signInCaseSensitive: false,
    signInPolicy: { allowedFirstAuthFactors: { emailOtp: true, password: cdkRequiresPasswordSignIn } },
    standardAttributes: { email: { mutable: true, required: true } }
  });

  const chat = new cognito.ResourceServerScope({ scopeName: 'chat', scopeDescription: 'Ask Brook' });
  const brook = users.addResourceServer('Brook', { identifier: 'brook', scopes: [chat] });
  const scopes = [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.resourceServer(brook, chat)];

  const domain = users.addDomain('SignInPages', {
    cognitoDomain: { domainPrefix: settings.signInDomainPrefix },
    managedLoginVersion: cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN
  });

  const bridgeAddresses = [`https://${settings.bridgeDomainName}/`, devServer, previewServer];
  const bridge = users.addClient('Bridge', {
    accessTokenValidity: cdk.Duration.minutes(15),
    authFlows: { user: true },
    authSessionValidity: timeToFetchTheCodeFromEmail,
    enableTokenRevocation: true,
    generateSecret: false,
    idTokenValidity: cdk.Duration.minutes(15),
    oAuth: {
      callbackUrls: bridgeAddresses,
      flows: { authorizationCodeGrant: true },
      logoutUrls: bridgeAddresses,
      scopes
    },
    preventUserExistenceErrors: true,
    refreshTokenRotationGracePeriod: cdk.Duration.seconds(10),
    refreshTokenValidity: cdk.Duration.days(30),
    supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO]
  });

  new cdk.CfnOutput(stack, 'UserPoolId', { value: users.userPoolId });

  new cognito.CfnManagedLoginBranding(stack, 'SignInPagesStyle', {
    clientId: bridge.userPoolClientId,
    useCognitoProvidedValues: true,
    userPoolId: users.userPoolId
  });

  return {
    signIn: {
      clientId: bridge.userPoolClientId,
      domainName: `${domain.domainName}.auth.${stack.region}.amazoncognito.com`,
      scopes: scopes.map((scope) => scope.scopeName).join(' '),
      url: domain.baseUrl()
    },
    tokens: { issuer: `https://${users.userPoolProviderUrl}`, clientId: bridge.userPoolClientId }
  };
}
