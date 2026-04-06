#!/usr/bin/env python3
import atexit, socket, time, os
import cv2, numpy as np, serial
from picamera2 import Picamera2
from flask import Flask, Response

app = Flask(__name__)
arduino = None

# Attempting Serial connection
try:
    arduino = serial.Serial("/dev/ttyACM0", 9600, timeout=0.1)
except Exception as e:
    print("Serial connection failed (Arduino not found):", e)


def stop_motors():
    if arduino and arduino.is_open:
        try:
            arduino.write(b"0,0\n")
            arduino.close()
        except:
            pass


atexit.register(stop_motors)

# --- STABLE CAMERA INITIALIZATION ---
picam2 = Picamera2()
# Use RGB888 and video_configuration for better stability
config = picam2.create_video_configuration({"format": "RGB888", "size": (640, 480)})
picam2.configure(config)
picam2.start()
time.sleep(0.5)


def generate_frames():
    # PID and Lane Constants
    LOWER_YELLOW = np.array([20, 100, 100])
    UPPER_YELLOW = np.array([35, 255, 255])
    LOWER_WHITE = np.array([0, 0, 180])
    UPPER_WHITE = np.array([180, 50, 255])
    Kp, Ki, Kd = 0.2, 0.0, 0.1
    base_speed = 80
    prev_error = 0
    integral = 0
    TARGET_X = 320
    yellow_is_right = True
    LANE_WIDTH_ESTIMATE = 450

    try:
        while True:
            # 1. Capture Frame
            frame = picam2.capture_array()

            # 2. Convert RGB to BGR for OpenCV
            frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)

            clean_img = frame.copy()
            roi = clean_img[300:460, 0:640]
            blurred_roi = cv2.GaussianBlur(roi, (5, 5), 0)
            hsv_img = cv2.cvtColor(blurred_roi, cv2.COLOR_RGB2HSV)

            # 3. Masking
            mask_yellow = cv2.inRange(hsv_img, LOWER_YELLOW, UPPER_YELLOW)
            mask_white = cv2.inRange(hsv_img, LOWER_WHITE, UPPER_WHITE)
            kernel = np.ones((5, 5), np.uint8)
            mask_yellow = cv2.morphologyEx(mask_yellow, cv2.MORPH_OPEN, kernel)
            mask_white = cv2.morphologyEx(mask_white, cv2.MORPH_OPEN, kernel)

            # 4. Moments / Lane Math
            M_y = cv2.moments(mask_yellow)
            M_w = cv2.moments(mask_white)
            cx_y = int(M_y["m10"] / M_y["m00"]) if M_y["m00"] > 0 else None
            cx_w = int(M_w["m10"] / M_w["m00"]) if M_w["m00"] > 0 else None

            if cx_y is not None and cx_w is not None:
                lane_center = (cx_y + cx_w) // 2
                yellow_is_right = cx_y > cx_w
            elif cx_y is not None:
                lane_center = (
                    cx_y - (LANE_WIDTH_ESTIMATE // 2)
                    if yellow_is_right
                    else cx_y + (LANE_WIDTH_ESTIMATE // 2)
                )
            elif cx_w is not None:
                lane_center = (
                    cx_w + (LANE_WIDTH_ESTIMATE // 2)
                    if yellow_is_right
                    else cx_w - (LANE_WIDTH_ESTIMATE // 2)
                )
            else:
                lane_center = TARGET_X

            # 5. PID Control
            error = lane_center - TARGET_X
            integral += error
            derivative = error - prev_error
            prev_error = error
            turn = (Kp * error) + (Ki * integral) + (Kd * derivative)

            current_speed = max(40, base_speed)
            left_speed = max(0, min(100, int(current_speed + turn)))
            right_speed = max(0, min(100, int(current_speed - turn)))

            # 6. Serial Output
            if cx_y is not None or cx_w is not None:
                command = f"{left_speed},{right_speed}\n".encode()
            else:
                command = b"0,0\n"
                integral = 0

            if arduino:
                try:
                    arduino.write(command)
                except:
                    pass

            # 7. Visualization
            vis = frame.copy()
            cv2.rectangle(vis, (0, 300), (640, 460), (0, 255, 0), 1)
            if cx_y is not None:
                cv2.circle(vis, (cx_y, 330), 6, (0, 255, 255), -1)
            if cx_w is not None:
                cv2.circle(vis, (cx_w, 330), 6, (255, 255, 255), -1)
            cv2.line(vis, (lane_center, 300), (lane_center, 460), (0, 128, 255), 2)
            cv2.line(vis, (TARGET_X, 300), (TARGET_X, 460), (0, 0, 255), 2)

            # Binary view for debugging
            binary_view = cv2.bitwise_or(mask_yellow, mask_white)
            # binary_3ch = cv2.cvtColor(binary_view, cv2.COLOR_GRAY2BGR)
            # combined_view = cv2.vconcat([vis, binary_3ch])

            # 8. Encode and Yield
            ret2, buffer = cv2.imencode(".jpg", binary_view)
            if not ret2:
                continue
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + buffer.tobytes() + b"\r\n"
            )

    finally:
        picam2.stop()


@app.route("/")
def video_feed():
    return Response(
        generate_frames(), mimetype="multipart/x-mixed-replace; boundary=frame"
    )


def get_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        IP = s.getsockname()[0]
    except:
        IP = "127.0.0.1"
    finally:
        s.close()
    return IP


if __name__ == "__main__":
    ip = get_ip()
    print(f"Open http://{ip}:5000")
    app.run(host="0.0.0.0", port=5000, threaded=True)
