#pragma once
#import <UIKit/UIKit.h>

NS_ASSUME_NONNULL_BEGIN
// Single foreground WebRTC session. Swift holds the consent state and is
// the only code allowed to send the encrypted signalling envelopes.
@interface XASSExchangeVideo : NSObject
@property(nonatomic, copy, nullable) void (^signal)(NSString *kind, NSString *sdp);
@property(nonatomic, copy, nullable) void (^stateChanged)(NSString *state);
@property(nonatomic, readonly) UIView *surface;
- (void)startPresenting;
- (void)confirmFrames;
- (void)watchOffer:(NSString *)sdp NS_SWIFT_NAME(watch(_:));
- (void)applyAnswer:(NSString *)sdp NS_SWIFT_NAME(answer(_:));
- (void)stop;
@end
NS_ASSUME_NONNULL_END
