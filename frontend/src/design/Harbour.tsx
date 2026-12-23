/**
 * Decorative Copenhagen harbour scene, drawn as inline SVG.
 * Named export: Harbour. Props: className?: string.
 * Purely decorative — aria-hidden, no interactive content, no baked-in text.
 * The original harbour.svg asset is also available at ./harbour.svg for
 * contexts that need a standalone image URL.
 */

export interface HarbourProps {
  className?: string;
}

export function Harbour({ className }: HarbourProps) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 450 175"
      aria-hidden="true"
      className={className}
      preserveAspectRatio="xMidYMax slice"
    >
      <circle cx="318" cy="65" r="52" fill="#ffce78" />
      <path
        fill="#96b8a8"
        d="M0 125v-40h57V70h75V48h8l6-43 7 43h8v36h20V63h52v29h140V74h67v51Z"
      />
      <g transform="translate(24 0)">
        <g transform="translate(0 62)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v64H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(38 49)">
          <path fill="#b45737" d="M0 0l19-16L38 0v77H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(76 74)">
          <path fill="#f5cd80" d="M0 0l19-16L38 0v52H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(114 65)">
          <path fill="#e5b9a2" d="M0 0l19-16L38 0v61H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(152 54)">
          <path fill="#84a494" d="M0 0l19-16L38 0v72H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(190 78)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v48H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(228 71)">
          <path fill="#b45737" d="M0 0l19-16L38 0v55H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(266 53)">
          <path fill="#f5cd80" d="M0 0l19-16L38 0v73H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5zM6 55h5v9h-5zM17 55h5v9h-5zM28 55h5v9h-5z" />
        </g>
        <g transform="translate(304 66)">
          <path fill="#e5b9a2" d="M0 0l19-16L38 0v60H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
        <g transform="translate(342 84)">
          <path fill="#84a494" d="M0 0l19-16L38 0v42H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5z" />
        </g>
        <g transform="translate(380 74)">
          <path fill="#d88f5c" d="M0 0l19-16L38 0v52H0Z" />
          <path fill="#734839" d="M-1 1l20-18L39 1h-4L19-12 3 1Z" />
          <path fill="#355755" d="M6 7h5v9h-5zM17 7h5v9h-5zM28 7h5v9h-5zM6 23h5v9h-5zM17 23h5v9h-5zM28 23h5v9h-5zM6 39h5v9h-5zM17 39h5v9h-5zM28 39h5v9h-5z" />
        </g>
      </g>
      <path fill="#4e8279" d="M0 124h450v51H0z" />
      <path
        stroke="#acd1bc"
        strokeWidth="3"
        d="M15 138h75m-51 9h70m122-13h42m42 5h97m-219 20h103m84 3h54M9 162h37"
      />
      <path fill="#194b46" d="M94 139h112l-13 13h-86z" />
      <path stroke="#173e39" strokeWidth="2" d="M159 136V44" />
      <path fill="#fff9e6" d="M155 51v81H99zm8 23 35 58h-35z" />
      <path
        fill="none"
        stroke="#254e42"
        strokeWidth="2"
        d="M200 25q8-2 12 5 2-8 12-9m4 18q6-2 10 3 2-6 9-7"
      />
    </svg>
  );
}
