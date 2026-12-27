import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { BrookSettings } from '../settings';

export interface TokenIssuer {
  clientId: string;
  issuer: string;
  scope: string;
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
const cognitoIgnoresOwnCodeEmailUnlessMfaIsOptional = cognito.Mfa.OPTIONAL;

export function addAuth(
  stack: cdk.Stack,
  settings: BrookSettings
): { signIn: SignIn; tokens: TokenIssuer; users: cognito.IUserPool } {
  const users = new cognito.UserPool(stack, 'Users', {
    accountRecovery: cognito.AccountRecovery.NONE,
    deletionProtection: true,
    email: cognito.UserPoolEmail.withSES({
      fromEmail: settings.signInCodesFrom,
      fromName: settings.hostedZoneName,
      sesVerifiedDomain: settings.hostedZoneName
    }),
    featurePlan: cognito.FeaturePlan.ESSENTIALS,
    keepOriginal: { email: true },
    mfa: cognitoIgnoresOwnCodeEmailUnlessMfaIsOptional,
    mfaSecondFactor: { email: true, otp: false, sms: false },
    removalPolicy: cdk.RemovalPolicy.RETAIN,
    selfSignUpEnabled: false,
    signInAliases: { email: true },
    signInCaseSensitive: false,
    signInPolicy: { allowedFirstAuthFactors: { emailOtp: true, password: cdkRequiresPasswordSignIn } },
    standardAttributes: { email: { mutable: true, required: true } }
  });

  const codeEmail = users.node.defaultChild as cognito.CfnUserPool;
  codeEmail.emailAuthenticationSubject = `Sign-in code for ${settings.bridgeDomainName}`;
  codeEmail.emailAuthenticationMessage =
    "Your sign-in code is {####}. Type it in the Verification code box. If you didn't try to sign in, you can ignore this email.";

  const conversations = new cognito.ResourceServerScope({
    scopeName: 'conversations',
    scopeDescription: 'Ask Brook and keep the conversations'
  });
  const brook = users.addResourceServer('Brook', { identifier: 'brook', scopes: [conversations] });
  const conversationsScope = cognito.OAuthScope.resourceServer(brook, conversations);
  const scopes = [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, conversationsScope];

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
    tokens: {
      clientId: bridge.userPoolClientId,
      issuer: users.userPoolProviderUrl,
      scope: conversationsScope.scopeName
    },
    users
  };
}
